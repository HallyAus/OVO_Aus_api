"""Data coordinator for OVO Energy Australia."""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from datetime import UTC, date, datetime, timedelta
from math import isfinite
from typing import TypeVar

from homeassistant.core import HomeAssistant
from homeassistant.exceptions import ConfigEntryAuthFailed
from homeassistant.helpers.update_coordinator import (
    TimestampDataUpdateCoordinator,
    UpdateFailed,
)
from homeassistant.util import dt as dt_util

from .account_extras import payment_rows, referral_snapshot
from .analytics.billing import current_cycle_bounds
from .analytics.hourly import process_hourly_data
from .analytics.insights import compute_insights
from .analytics.interval import process_interval_data
from .api import (
    OVOEnergyAUApiClient,
    OVOEnergyAUApiClientAuthenticationError,
    OVOEnergyAUApiClientCommunicationError,
    OVOEnergyAUApiClientError,
)
from .const import (
    ACCOUNT_UPDATE_INTERVAL,
    AU_TIMEZONE,
    DOMAIN,
    FAST_UPDATE_INTERVAL,
    RATE_FIELDS,
    USAGE_UPDATE_INTERVAL,
    VEHICLE_DISCOVERY_INTERVAL,
)
from .models import PlanConfig
from .tariffs import (
    detect_plan_type,
    get_current_product,
    get_product_rates,
    get_standing_charge_cents,
    update_plan_config_rates,
)
from .time_utils import parse_ovo_datetime
from .vehicle import OVOVehicleAuthorizationUnavailable, OVOVehicleCommunicationError

_LOGGER = logging.getLogger(__name__)
_T = TypeVar("_T")


async def _capture(coro: Awaitable[_T]) -> _T | Exception:
    """Await a coroutine and return any Exception instead of cancelling siblings."""
    try:
        return await coro
    except Exception as err:
        return err

_HOURLY_ENTRY_KEYS = (
    "solar_entries",
    "grid_entries",
    "return_to_grid_entries",
)


def _within_interval(fetched_at: datetime, interval: timedelta) -> bool:
    """Measure elapsed time through both Sydney clock changes and reject future dates."""
    elapsed: timedelta = dt_util.now(AU_TIMEZONE).astimezone(UTC) - fetched_at.astimezone(UTC)
    return timedelta(0) <= elapsed < interval


def _meter_readings(data: dict) -> dict:
    """Keep measured values, including zero, before analytics can fill gaps with zero."""
    result = data.copy()
    for key in ("export", "solar"):
        rows = data.get(key)
        if isinstance(rows, list):
            result[key] = [
                row for row in rows
                if isinstance(row, dict)
                and isinstance(value := row.get("consumption"), int | float)
                and not isinstance(value, bool)
                and isfinite(value)
            ]
    return result


def _usable_plan(data: dict) -> bool:
    """Recheck the selected agreement, including when a new plan takes effect."""
    product = get_current_product(data)
    name = product.get("displayName")
    prices = get_product_rates(data)
    return (
        isinstance(name, str) and bool(name.strip())
        and get_standing_charge_cents(product) is not None
        and any(key in prices for key in RATE_FIELDS.values())
    )


@dataclass(frozen=True, slots=True, repr=False)
class _Snapshot:
    """A single account response, with its actual fetch time and optional query end."""

    data: dict
    fetched_at: datetime
    query_date: date | None = None


class OVOEnergyAUDataUpdateCoordinator(TimestampDataUpdateCoordinator):
    """Fetch and process data from OVO Energy Australia API."""

    def __init__(
        self,
        hass: HomeAssistant,
        client: OVOEnergyAUApiClient,
        account_id: str,
        plan_config: PlanConfig | None = None,
        auto_detect_plan: bool = True,
        auto_detect_billing_cycle: bool = True,
        consolidate_devices: bool = False,
    ) -> None:
        """Initialize the coordinator."""
        self.client = client
        self.account_id = account_id
        self.plan_config = plan_config or PlanConfig()
        self.auto_detect_plan = auto_detect_plan
        self.auto_detect_billing_cycle = auto_detect_billing_cycle
        self.consolidate_devices = consolidate_devices
        self.account_device_id: str | None = None
        self._sources: dict[str, _Snapshot] = {}
        self._force_next_refresh = False
        self._no_vehicle: tuple[str, datetime] | None = None
        self.interval_last_success_time: datetime | None = None
        self._vehicle_warning_active = False
        self.known_vehicle_ids: set[str] = set()
        self.vehicle_last_success_time: datetime | None = None
        self._hourly_warning_active = False
        self._last_good_referral: dict | None = None
        self._last_good_hourly_raw: dict | None = None
        self.hourly_data_status = "unavailable"
        self.hourly_data_stale = False
        self.hourly_last_success_time: datetime | None = None
        self.hourly_data_issue: str | None = "not_yet_loaded"

        super().__init__(
            hass,
            _LOGGER,
            name=DOMAIN,
            update_interval=FAST_UPDATE_INTERVAL,
        )

    async def async_request_refresh(self) -> None:
        """Let explicit entity updates bypass the cache, retaining HA's debounce."""
        self._force_next_refresh = True
        await super().async_request_refresh()

    async def async_refresh(self) -> None:
        """An immediate manual refresh must also check for a newly linked vehicle."""
        self._force_next_refresh = True
        await super().async_refresh()

    def _get_cached(
        self,
        name: str,
        interval: timedelta = ACCOUNT_UPDATE_INTERVAL,
        *,
        query_date: date | None = None,
    ) -> _Snapshot | None:
        """Return a still-valid cached snapshot without mutating ``self._sources``."""
        cached = self._sources.get(name)
        if (
            cached is not None
            and cached.query_date == query_date
            and _within_interval(cached.fetched_at, interval)
        ):
            return cached
        return None

    async def _fetch_fresh(
        self,
        name: str,
        fetch: Callable[[], Awaitable[dict]],
        *,
        query_date: date | None = None,
    ) -> _Snapshot:
        """Fetch and validate a fresh source snapshot without mutating ``self._sources``."""
        data = await fetch()
        if data is None and name == "hourly":
            data = {}  # A null hourly response has the same stale fallback as an empty list.
        if not isinstance(data, dict) or str(data.get("id", self.account_id)) != str(self.account_id):
            raise OVOEnergyAUApiClientError("Invalid account response")
        if name == "hourly":
            data = _meter_readings(data)
        elif name == "interval":
            data = {
                period: _meter_readings(series) if isinstance(series, dict) else series
                for period, series in data.items()
            }
        return _Snapshot(data, dt_util.now(AU_TIMEZONE), query_date)

    async def _get_account(self) -> dict:
        """Keep only this active account's required fields, never the address book."""
        contact = await self.client.get_contact_info()
        for account in contact.get("accounts") or []:
            if (
                isinstance(account, dict)
                and not account.get("closed", False)
                and str(account.get("id")) == str(self.account_id)
            ):
                return {
                    "customerId": account.get("customerId"),
                    "customerOrientatedBalance": account.get("customerOrientatedBalance"),
                    "hasSolar": account.get("hasSolar", False),
                }
        raise OVOEnergyAUApiClientError("Active account unavailable")

    def _get_cached_vehicles(
        self, customer_id: str | None
    ) -> tuple[list[dict], tuple[str, datetime] | None] | None:
        """Return a still-valid confirmed-empty vehicle discovery result, if any."""
        previous = self._no_vehicle
        if (
            isinstance(customer_id, str)
            and customer_id.strip()
            and not self.known_vehicle_ids
            and previous is not None
            and previous[0] == customer_id
            and _within_interval(previous[1], VEHICLE_DISCOVERY_INTERVAL)
        ):
            return [], previous
        return None

    async def _fetch_vehicles(
        self, customer_id: str | None
    ) -> tuple[list[dict], tuple[str, datetime] | None]:
        """Back off only after confirmed absence for this account and customer."""
        if not isinstance(customer_id, str) or not customer_id.strip():
            raise OVOVehicleCommunicationError("Vehicle account unavailable")
        if (cached := self._get_cached_vehicles(customer_id)) is not None:
            return cached
        vehicles = await self.client.get_vehicle_data(self.account_id, customer_id)
        if not isinstance(vehicles, list) or any(
            not isinstance(v, dict) or not isinstance(v.get("id"), str) or not v["id"]
            for v in vehicles
        ):
            raise OVOVehicleCommunicationError("Invalid vehicle list")
        no_vehicle = (
            (customer_id, dt_util.now(AU_TIMEZONE))
            if not vehicles and not self.known_vehicle_ids
            else None
        )
        return vehicles, no_vehicle

    async def _fetch_account_and_vehicles(
        self,
    ) -> tuple[
        _Snapshot | Exception,
        tuple[list[dict], tuple[str, datetime] | None] | Exception,
    ]:
        """Fetch account metadata, then immediately probe vehicle data."""
        try:
            contact = await self._fetch_fresh("account", self._get_account)
        except Exception as err:
            return err, OVOVehicleCommunicationError("Vehicle account unavailable")
        customer_id = contact.data.get("customerId")
        try:
            vehicles_result = await self._fetch_vehicles(customer_id)
        except Exception as err:
            return contact, err
        return contact, vehicles_result

    async def _async_update_data(self) -> dict:
        """Refresh due sources concurrently, then derive current results on every HA tick."""
        if self._force_next_refresh:
            self._force_next_refresh = False
            self._sources.clear()
            self._no_vehicle = None
        try:
            failed_sources: list[str] = []
            # An agreement can expire before its six hours are up.
            cached_plan = self._sources.get("product_agreements")
            if cached_plan is not None and not _usable_plan(cached_plan.data):
                self._sources.pop("product_agreements")

            # Sydney time, not HA-local: near midnight an HA instance in
            # another timezone would otherwise request the wrong date window.
            now = dt_util.now(AU_TIMEZONE)
            query_start = (now - timedelta(days=8)).strftime("%Y-%m-%d")
            query_end = now.strftime("%Y-%m-%d")
            window_end = now.date()

            # Resolve still-valid cached snapshots synchronously so fully-cached
            # 5-minute ticks do not allocate asyncio tasks or yield needlessly.
            missing_source = OVOEnergyAUApiClientError("Source not fetched")
            cached_interval = self._get_cached("interval", USAGE_UPDATE_INTERVAL)
            cached_agreements = self._get_cached(
                "product_agreements", ACCOUNT_UPDATE_INTERVAL
            )
            cached_hourly = self._get_cached(
                "hourly", USAGE_UPDATE_INTERVAL, query_date=window_end
            )
            cached_statements = self._get_cached("statements", ACCOUNT_UPDATE_INTERVAL)
            cached_extras = self._get_cached("extras", ACCOUNT_UPDATE_INTERVAL)
            cached_contact = self._get_cached("account", ACCOUNT_UPDATE_INTERVAL)
            cached_vehicles = (
                self._get_cached_vehicles(cached_contact.data.get("customerId"))
                if cached_contact is not None
                else None
            )
            cached_billing = self._get_cached("billing", ACCOUNT_UPDATE_INTERVAL)
            cached_usage = self._get_cached("usage_info", ACCOUNT_UPDATE_INTERVAL)

            interval_result: _Snapshot | Exception = (
                cached_interval if cached_interval is not None else missing_source
            )
            agreements_result: _Snapshot | Exception = (
                cached_agreements if cached_agreements is not None else missing_source
            )
            hourly_result: _Snapshot | Exception = (
                cached_hourly if cached_hourly is not None else missing_source
            )
            statements_result: _Snapshot | Exception = (
                cached_statements if cached_statements is not None else missing_source
            )
            extras_result: _Snapshot | Exception = (
                cached_extras if cached_extras is not None else missing_source
            )
            contact_result: _Snapshot | Exception = (
                cached_contact if cached_contact is not None else missing_source
            )
            vehicles_result: (
                tuple[list[dict], tuple[str, datetime] | None] | Exception
            ) = (
                cached_vehicles
                if cached_vehicles is not None
                else OVOVehicleCommunicationError("Vehicle account unavailable")
            )
            billing_result: _Snapshot | Exception = (
                cached_billing if cached_billing is not None else missing_source
            )
            usage_result: _Snapshot | Exception = (
                cached_usage if cached_usage is not None else missing_source
            )

            # Fetch only due sources concurrently. Vehicle discovery chains
            # directly off account metadata so Kaluza/Firestore requests
            # overlap with the remaining MyOVO GraphQL queries.
            pending: list[Awaitable[None]] = []

            async def run_interval() -> None:
                nonlocal interval_result
                interval_result = await _capture(
                    self._fetch_fresh(
                        "interval",
                        lambda: self.client.get_interval_data(self.account_id),
                    )
                )

            async def run_agreements() -> None:
                nonlocal agreements_result
                agreements_result = await _capture(
                    self._fetch_fresh(
                        "product_agreements",
                        lambda: self.client.get_product_agreements(self.account_id),
                    )
                )

            async def run_hourly() -> None:
                nonlocal hourly_result
                hourly_result = await _capture(
                    self._fetch_fresh(
                        "hourly",
                        lambda: self.client.get_hourly_data(
                            self.account_id, query_start, query_end
                        ),
                        query_date=window_end,
                    )
                )

            async def run_statements() -> None:
                nonlocal statements_result
                statements_result = await _capture(
                    self._fetch_fresh(
                        "statements",
                        lambda: self.client.get_statements(self.account_id),
                    )
                )

            async def run_extras() -> None:
                nonlocal extras_result
                extras_result = await _capture(
                    self._fetch_fresh(
                        "extras",
                        lambda: self.client.get_account_extras(self.account_id),
                    )
                )

            async def run_account_and_vehicles() -> None:
                nonlocal contact_result, vehicles_result
                contact_result, vehicles_result = (
                    await self._fetch_account_and_vehicles()
                )

            async def run_vehicles(customer_id: str | None) -> None:
                nonlocal vehicles_result
                vehicles_result = await _capture(self._fetch_vehicles(customer_id))

            async def run_billing() -> None:
                nonlocal billing_result
                billing_result = await _capture(
                    self._fetch_fresh(
                        "billing",
                        lambda: self.client.get_billing_overview(self.account_id),
                    )
                )

            async def run_usage() -> None:
                nonlocal usage_result
                usage_result = await _capture(
                    self._fetch_fresh(
                        "usage_info",
                        lambda: self.client.get_usage_info(self.account_id),
                    )
                )

            if cached_interval is None:
                pending.append(run_interval())
            if cached_agreements is None:
                pending.append(run_agreements())
            if cached_hourly is None:
                pending.append(run_hourly())
            if cached_statements is None:
                pending.append(run_statements())
            if cached_extras is None:
                pending.append(run_extras())
            if cached_contact is None:
                pending.append(run_account_and_vehicles())
            elif cached_vehicles is None:
                pending.append(run_vehicles(cached_contact.data.get("customerId")))
            if cached_billing is None:
                pending.append(run_billing())
            if cached_usage is None:
                pending.append(run_usage())

            if len(pending) == 1:
                await pending[0]
            elif len(pending) > 1:
                await asyncio.gather(*pending)

            for item in (
                interval_result,
                agreements_result,
                hourly_result,
                statements_result,
                extras_result,
                contact_result,
                vehicles_result,
                billing_result,
                usage_result,
            ):
                if isinstance(item, OVOEnergyAUApiClientAuthenticationError):
                    raise item

            # 1. Interval data (daily/monthly/yearly) — primary source.
            if isinstance(interval_result, Exception):
                self._sources.pop("interval", None)
                raise interval_result
            interval = interval_result
            self._sources.pop("interval", None)
            interval_data = interval.data

            # Validate statements before interval processing so an auto-detected
            # billing cycle day is applied in a single pass.
            self._sources.pop("statements", None)
            statements_list: list[dict] = []
            latest_bill: dict = {}
            try:
                if isinstance(statements_result, Exception):
                    raise statements_result
                bills = statements_result
                statements = bills.data.get("statements")
                if not isinstance(statements, list) or any(
                    not isinstance(row, dict)
                    or not any(
                        parse_ovo_datetime(row.get(key))
                        for key in ("issueDate", "periodTo", "periodFrom")
                    )
                    for row in statements
                ):
                    raise OVOEnergyAUApiClientError("Invalid statements")
                # Newest first (by issue date, falling back to period end)
                statements_list = sorted(
                    statements,
                    key=lambda s: s.get("issueDate") or s.get("periodTo") or "",
                    reverse=True,
                )
                if statements_list:
                    latest = statements_list[0]
                    if self.auto_detect_billing_cycle and latest.get("periodFrom"):
                        stmt_dt = parse_ovo_datetime(latest["periodFrom"])
                        if (
                            stmt_dt
                            and 1 <= stmt_dt.day <= 31
                            and stmt_dt.day != self.plan_config.billing_cycle_day
                        ):
                            _LOGGER.info(
                                "Auto-detected billing cycle start day %d from latest statement",
                                stmt_dt.day,
                            )
                            self.plan_config.billing_cycle_day = stmt_dt.day
                    charges_total = ((latest.get("charges") or {}).get("total") or {})
                    latest_bill = {
                        "total": charges_total.get("value"),
                        "closing_balance": (latest.get("closingBalance") or {}).get("value"),
                        "opening_balance": (latest.get("openingBalance") or {}).get("value"),
                        "period_from": latest.get("periodFrom"),
                        "period_to": latest.get("periodTo"),
                        "issue_date": latest.get("issueDate"),
                        "download_url": latest.get("downloadUrl"),
                    }
                self._sources["statements"] = bills
            except Exception as err:
                _LOGGER.debug("Failed to fetch statements: %s", type(err).__name__)
                failed_sources.append("statements")
                statements_list = []
                latest_bill = {}

            processed = process_interval_data(
                interval_data, self.plan_config.billing_cycle_day
            )
            # The monthly dictionary also contains empty breakdown lists when
            # OVO has supplied no dated meter readings. A real zero is valid.
            if any(
                processed[period].get(key)
                for period in ("daily", "monthly", "yearly")
                for key in ("grid_latest", "solar_latest")
            ):
                self._sources["interval"] = interval
                self.interval_last_success_time = interval.fetched_at
            else:
                failed_sources.append("interval")

            # 2. Product agreements (plan info)
            self._sources.pop("product_agreements", None)
            agreements: _Snapshot | None = None
            try:
                if isinstance(agreements_result, Exception):
                    raise agreements_result
                agreements = agreements_result
                processed["product_agreements"] = agreements.data
                if self.auto_detect_plan:
                    product = get_current_product(processed)
                    detected_plan = detect_plan_type(product.get("displayName", ""))
                    if detected_plan and detected_plan != self.plan_config.plan_type:
                        _LOGGER.info(
                            "OVO energy plan changed from %s to %s",
                            self.plan_config.plan_type,
                            detected_plan,
                        )
                        self.plan_config.plan_type = detected_plan
                # Choosing a plan or a schedule need not lock every price.
                # Older pinned entries retain their original fallback values.
                if self.auto_detect_plan or self.plan_config.rate_overrides is not None:
                    update_plan_config_rates(self.plan_config, processed)
            except Exception as err:
                _LOGGER.error("Failed to fetch product agreements: %s", type(err).__name__)
                processed["product_agreements"] = None
            if not get_current_product(processed):
                failed_sources.append("product_agreements")
            elif get_standing_charge_cents(get_current_product(processed)) is None:
                failed_sources.append("supply_charge")
            elif agreements is not None and _usable_plan(processed):
                self._sources["product_agreements"] = agreements
            else:
                failed_sources.append("product_agreements")

            # 3. Hourly data - last 8 days to cover all 7-day-ago sensors
            # and handle month boundaries (e.g., yesterday on the 1st).
            self._sources.pop("hourly", None)
            try:
                if isinstance(hourly_result, Exception):
                    raise hourly_result
                hourly_source = hourly_result
                hourly = self._hourly_for_date(hourly_source.data, processed, window_end)
                if not self._hourly_payload_is_usable(hourly):
                    if self._hourly_warning_active:
                        _LOGGER.debug(
                            "Hourly data response still contains no usable entries"
                        )
                    else:
                        _LOGGER.warning(
                            "Hourly data response contains no usable entries"
                        )
                    self._hourly_warning_active = True
                    self._use_hourly_fallback(processed, "empty_response", window_end)
                else:
                    self._sources["hourly"] = hourly_source
                    processed["hourly"] = hourly
                    self._last_good_hourly_raw = hourly_source.data
                    self.hourly_data_status = "fresh"
                    self.hourly_data_stale = False
                    self.hourly_last_success_time = hourly_source.fetched_at
                    self.hourly_data_issue = None
                    if self._hourly_warning_active:
                        _LOGGER.info("Hourly data access has recovered")
                        self._hourly_warning_active = False
            except Exception as err:
                if self._hourly_warning_active:
                    _LOGGER.debug(
                        "Hourly data remains unavailable (%s)", type(err).__name__
                    )
                else:
                    _LOGGER.warning(
                        "Hourly data is unavailable (%s)", type(err).__name__
                    )
                self._hourly_warning_active = True
                self._use_hourly_fallback(processed, "fetch_error", window_end)

            # 4. Analytics insights & bill estimate
            compute_insights(processed)
            self._apply_bill_estimate(processed)

            # 4c. Billing statements (already validated above)
            processed["statements"] = statements_list
            processed["latest_bill"] = latest_bill

            # 4d. Payments + refer-a-friend
            self._sources.pop("extras", None)
            if isinstance(extras_result, Exception):
                _LOGGER.debug(
                    "Failed to fetch account extras: %s", type(extras_result).__name__
                )
                extras_source = None
                extras = {}
            else:
                extras_source = extras_result
                extras = extras_source.data
            payments = payment_rows(extras.get("payments"))
            processed["payments_unavailable"] = payments is None
            processed["payments"] = payments or []
            processed["latest_payment"] = payments[0] if payments else {}
            flex = extras.get("flex")
            processed["flex"] = {"onboarded": flex.get("hasOnboarded")} if isinstance(flex, dict) else {}

            snapshot = (
                referral_snapshot(extras.get("raf"), extras_source.fetched_at)
                if extras_source is not None else None
            )
            if snapshot is not None:
                self._last_good_referral = snapshot
                processed["referral"] = snapshot
                if payments is not None and extras_source is not None:
                    self._sources["extras"] = extras_source
            elif self._last_good_referral is not None:
                processed["referral"] = {**self._last_good_referral, "data_status": "stale"}
            else:
                processed["referral"] = {"data_status": "unknown"}

            # 4e. Account metadata is also the source of the customer ID used
            # for OVO's separate, account-scoped Kaluza vehicle sign-in.
            self._sources.pop("account", None)
            processed["account_balance"] = None
            processed["has_solar"] = None
            if isinstance(contact_result, Exception):
                _LOGGER.debug(
                    "Failed to fetch contact info: %s", type(contact_result).__name__
                )
                failed_sources.append("account")
            else:
                contact = contact_result
                processed["account_balance"] = contact.data["customerOrientatedBalance"]
                processed["has_solar"] = contact.data["hasSolar"]
                customer_id = contact.data["customerId"]
                if isinstance(customer_id, str) and customer_id.strip():
                    self._sources["account"] = contact
                else:
                    failed_sources.append("account")

            # 4f. Read-only Kaluza vehicle telemetry, preferences, schedules,
            # charge plan, and monthly device energy. `flex.hasOnboarded` is a
            # separate MyOVO feature flag and is not a reliable EV Control
            # indicator, so vehicle discovery must be probed independently.
            if isinstance(vehicles_result, Exception):
                self._no_vehicle = None
                if not self._vehicle_warning_active:
                    _LOGGER.warning(
                        "Vehicle data is unavailable: %s", type(vehicles_result).__name__
                    )
                    self._vehicle_warning_active = True
                else:
                    _LOGGER.debug(
                        "Vehicle data remains unavailable: %s",
                        type(vehicles_result).__name__,
                    )
                processed["vehicles"] = []
                processed["vehicle_status"] = "unavailable"
                if isinstance(vehicles_result, OVOVehicleAuthorizationUnavailable):
                    processed["vehicle_issues"] = ["authorization"]
                elif isinstance(
                    vehicles_result, OVOVehicleCommunicationError | TimeoutError
                ):
                    processed["vehicle_issues"] = ["communication"]
                else:
                    processed["vehicle_issues"] = ["fetch_error"]
            else:
                vehicles, self._no_vehicle = vehicles_result
                found = {v["id"] for v in vehicles}
                missing = self.known_vehicle_ids - found
                self.known_vehicle_ids.update(found)
                processed["vehicles"] = vehicles
                issues = {
                    section for v in vehicles
                    for section in v.get("unavailable_sections", ())
                    if section in {"charge_plan", "charging_times", "monthly_energy"}
                }
                if missing:
                    issues.add("missing_vehicle")
                if any(v.get("status") == "Deauthorised" for v in vehicles):
                    issues.add("vendor_authorization")
                if issues:
                    processed["vehicle_status"] = "partial" if vehicles else "missing"
                    processed["vehicle_issues"] = sorted(issues)
                else:
                    processed["vehicle_status"] = "available" if vehicles else "none_found"
                    if vehicles:
                        self.vehicle_last_success_time = dt_util.now(AU_TIMEZONE)
                    if self._vehicle_warning_active:
                        _LOGGER.info("Vehicle data access has recovered")
                        self._vehicle_warning_active = False

            # 4g. Direct debit + current unbilled charge summary
            self._sources.pop("billing", None)
            try:
                if isinstance(billing_result, Exception):
                    raise billing_result
                billing = billing_result
                information = billing.data.get("billingInformation")
                charges = billing.data.get("unbilledCharges")
                processed["billing_information"] = information if isinstance(information, dict) else {}
                processed["unbilled_charges"] = charges if isinstance(charges, dict) else {}
                if (
                    isinstance(information, dict) and isinstance(charges, dict)
                    and ("minimumDirectDebitAmount" in information or "directDebitDetails" in information)
                    and any(key in charges for key in ("billProgress", "electricity", "solar"))
                ):
                    self._sources["billing"] = billing
                else:
                    failed_sources.append("billing")
            except Exception as err:
                _LOGGER.debug("Failed to fetch billing overview: %s", type(err).__name__)
                failed_sources.append("billing")
                processed["billing_information"] = {}
                processed["unbilled_charges"] = {}

            # 5. Usage info (timezone, meter type)
            self._sources.pop("usage_info", None)
            try:
                if isinstance(usage_result, Exception):
                    raise usage_result
                usage = usage_result
                usage_v2 = usage.data.get("usageV2")
                if not isinstance(usage_v2, dict):
                    raise OVOEnergyAUApiClientError("Invalid usage information")
                last_read = (usage_v2.get("lastMeterRead") or {}).get("date")
                if not (usage_v2.get("meterType") or usage_v2.get("timezone") or last_read):
                    raise OVOEnergyAUApiClientError("Missing usage information")
                processed["meter_type"] = usage_v2.get("meterType")
                processed["api_timezone"] = usage_v2.get("timezone")
                processed["last_meter_read"] = last_read
                self._sources["usage_info"] = usage
            except Exception as err:
                _LOGGER.debug("Failed to fetch usage info: %s", type(err).__name__)
                failed_sources.append("usage_info")

            processed["failed_sources"] = failed_sources
            return processed

        except OVOEnergyAUApiClientAuthenticationError:
            raise ConfigEntryAuthFailed("OVO authentication was rejected") from None
        except OVOEnergyAUApiClientCommunicationError:
            raise UpdateFailed("Communication error contacting OVO") from None
        except OVOEnergyAUApiClientError:
            raise UpdateFailed("OVO API returned invalid data") from None
        except Exception as err:
            _LOGGER.error("Unexpected error fetching OVO Energy data (%s)", type(err).__name__)
            raise UpdateFailed("Unexpected error fetching OVO data") from None

    def _hourly_for_date(self, raw: dict, processed: dict, today: date) -> dict:
        """Apply today's window and current tariff settings, including during outages."""
        return process_hourly_data(
            raw,
            self.plan_config,
            start_date=today - timedelta(days=7),
            end_date=today,
            agreements=processed.get("product_agreements") if self.auto_detect_plan else None,
        )

    @staticmethod
    def _hourly_payload_is_usable(hourly: dict) -> bool:
        """Return whether processing yielded at least one real hourly entry."""
        return any(hourly.get(key) for key in _HOURLY_ENTRY_KEYS)

    def _apply_bill_estimate(self, processed: dict) -> None:
        """Project the current billing cycle from month-to-date usage."""
        try:
            # A failed or partial agreement lookup must not make supply look free.
            standing_cents = get_standing_charge_cents(get_current_product(processed))
            if standing_cents is None:
                processed["bill_estimate"] = {}
                return
            standing_daily = standing_cents / 100  # Convert to AUD

            # Month-to-date bill
            mtd = processed.get("month_to_date", {})
            mtd_days = mtd.get("days", 0) or 0
            mtd_grid = mtd.get("grid_charge", 0) or 0
            # Export credits reduce the bill. Solar generation is a
            # separate measurement and is not itself a bill credit.
            mtd_export_credit = abs(mtd.get("return_to_grid_charge", 0) or 0)
            mtd_standing = standing_daily * mtd_days
            mtd_bill = mtd_grid + mtd_standing - mtd_export_credit

            # Project the full billing cycle (calendar month when the
            # billing cycle day is 1)
            if mtd_days > 0:
                now_au = dt_util.now(AU_TIMEZONE)
                cycle_start, cycle_next = current_cycle_bounds(
                    now_au.date(), self.plan_config.billing_cycle_day
                )
                days_in_month = (cycle_next - cycle_start).days
                daily_avg_net = mtd_bill / mtd_days
                projected_bill = daily_avg_net * days_in_month
                remaining_bill = daily_avg_net * (days_in_month - mtd_days)

                processed["bill_estimate"] = {
                    "mtd_bill": round(mtd_bill, 2),
                    "mtd_grid_cost": round(mtd_grid, 2),
                    "mtd_export_credit": round(mtd_export_credit, 2),
                    "mtd_standing_charge": round(mtd_standing, 2),
                    "mtd_days": mtd_days,
                    "standing_charge_daily": round(standing_daily, 2),
                    "projected_bill": round(projected_bill, 2),
                    "remaining_estimate": round(remaining_bill, 2),
                    "daily_average_net": round(daily_avg_net, 2),
                    "days_in_month": days_in_month,
                    "days_remaining": days_in_month - mtd_days,
                }
            else:
                processed["bill_estimate"] = {}
        except Exception as err:
            _LOGGER.debug("Failed to calculate bill estimate: %s", type(err).__name__)
            processed["bill_estimate"] = {}

    def _use_hourly_fallback(self, processed: dict, issue: str, today: date) -> None:
        """Preserve stale readings without carrying yesterday's totals into a new month."""
        self.hourly_data_issue = issue
        fallback = (
            self._hourly_for_date(self._last_good_hourly_raw, processed, today)
            if self._last_good_hourly_raw is not None else {}
        )
        if not self._hourly_payload_is_usable(fallback):
            processed.pop("hourly", None)
            self.hourly_data_status = "unavailable"
            self.hourly_data_stale = False
            return

        processed["hourly"] = fallback
        self.hourly_data_status = "stale"
        self.hourly_data_stale = True
