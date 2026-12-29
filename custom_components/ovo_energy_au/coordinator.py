"""Data coordinator for OVO Energy Australia."""

from __future__ import annotations

import logging
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from datetime import UTC, date, datetime, timedelta
from math import isfinite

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
    OVOEnergyAUApiRateLimited,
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

    async def _read_source(
        self,
        name: str,
        fetch: Callable[[], Awaitable[dict]],
        interval: timedelta = ACCOUNT_UPDATE_INTERVAL,
        *,
        query_date: date | None = None,
    ) -> _Snapshot:
        """Only the caller can accept a response after source-specific validation.

        Take the old snapshot out before processing so a failed fetch or an
        unusable response is retried on the next tick, even after a forced read.
        """
        cached = self._sources.pop(name, None)
        if (
            cached is not None
            and cached.query_date == query_date
            and _within_interval(cached.fetched_at, interval)
        ):
            return cached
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

    async def _get_vehicles(self, customer_id: str | None) -> list[dict]:
        """Back off only after confirmed absence for this account and customer."""
        previous, self._no_vehicle = self._no_vehicle, None
        if not isinstance(customer_id, str) or not customer_id.strip():
            raise OVOVehicleCommunicationError("Vehicle account unavailable")
        if (
            not self.known_vehicle_ids
            and previous is not None
            and previous[0] == customer_id
            and _within_interval(previous[1], VEHICLE_DISCOVERY_INTERVAL)
        ):
            self._no_vehicle = previous
            return []
        vehicles = await self.client.get_vehicle_data(self.account_id, customer_id)
        if not isinstance(vehicles, list) or any(
            not isinstance(v, dict) or not isinstance(v.get("id"), str) or not v["id"]
            for v in vehicles
        ):
            raise OVOVehicleCommunicationError("Invalid vehicle list")
        if not vehicles and not self.known_vehicle_ids:
            self._no_vehicle = (customer_id, dt_util.now(AU_TIMEZONE))
        return vehicles

    async def _async_update_data(self) -> dict:
        """Refresh due sources, then derive current results on every HA tick."""
        if self._force_next_refresh:
            self._force_next_refresh = False
            self._sources.clear()
            self._no_vehicle = None
        try:
            failed_sources: list[str] = []
            # 1. Interval data (daily/monthly/yearly)
            interval = await self._read_source(
                "interval", lambda: self.client.get_interval_data(self.account_id), USAGE_UPDATE_INTERVAL
            )
            interval_data = interval.data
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
            try:
                # An agreement can expire before its six hours are up.
                cached_plan = self._sources.get("product_agreements")
                if cached_plan is not None and not _usable_plan(cached_plan.data):
                    self._sources.pop("product_agreements")
                agreements = await self._read_source(
                    "product_agreements", lambda: self.client.get_product_agreements(self.account_id)
                )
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
            except OVOEnergyAUApiClientAuthenticationError:
                raise
            except Exception as err:
                _LOGGER.error("Failed to fetch product agreements: %s", type(err).__name__)
                processed["product_agreements"] = None
            if not get_current_product(processed):
                failed_sources.append("product_agreements")
            elif get_standing_charge_cents(get_current_product(processed)) is None:
                failed_sources.append("supply_charge")
            elif _usable_plan(processed):
                self._sources["product_agreements"] = agreements
            else:
                failed_sources.append("product_agreements")

            # 3. Hourly data - fetch last 8 days to cover all 7-day-ago sensors
            # and handle month boundaries (e.g., yesterday on the 1st).
            # Sydney time, not HA-local: near midnight an HA instance in
            # another timezone would otherwise request the wrong date window
            now = dt_util.now(AU_TIMEZONE)
            query_start = (now - timedelta(days=8)).strftime("%Y-%m-%d")
            query_end = now.strftime("%Y-%m-%d")
            window_end = now.date()

            try:
                hourly_source = await self._read_source(
                    "hourly",
                    lambda: self.client.get_hourly_data(self.account_id, query_start, query_end),
                    USAGE_UPDATE_INTERVAL,
                    query_date=window_end,
                )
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
            except OVOEnergyAUApiClientAuthenticationError:
                raise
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

            # 4. Analytics insights
            compute_insights(processed)

            # 4b. Calculate bill estimate (rebuilt if auto-detect moves the cycle)
            self._apply_bill_estimate(processed)

            # 4c. Billing statements (real bills with PDF links)
            try:
                bills = await self._read_source(
                    "statements", lambda: self.client.get_statements(self.account_id)
                )
                statements = bills.data.get("statements")
                if not isinstance(statements, list) or any(
                    not isinstance(row, dict)
                    or not any(parse_ovo_datetime(row.get(key)) for key in ("issueDate", "periodTo", "periodFrom"))
                    for row in statements
                ):
                    raise OVOEnergyAUApiClientError("Invalid statements")
                # Newest first (by issue date, falling back to period end)
                statements = sorted(
                    statements,
                    key=lambda s: s.get("issueDate") or s.get("periodTo") or "",
                    reverse=True,
                )
                processed["statements"] = statements
                if statements:
                    latest = statements[0]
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
                            if interval_data:
                                reprocessed = process_interval_data(
                                    interval_data, self.plan_config.billing_cycle_day
                                )
                                processed.update(reprocessed)
                                # The estimate above used the previous cycle bounds.
                                self._apply_bill_estimate(processed)
                    charges_total = ((latest.get("charges") or {}).get("total") or {})
                    processed["latest_bill"] = {
                        "total": charges_total.get("value"),
                        "closing_balance": (latest.get("closingBalance") or {}).get("value"),
                        "opening_balance": (latest.get("openingBalance") or {}).get("value"),
                        "period_from": latest.get("periodFrom"),
                        "period_to": latest.get("periodTo"),
                        "issue_date": latest.get("issueDate"),
                        "download_url": latest.get("downloadUrl"),
                    }
                else:
                    processed["latest_bill"] = {}
                self._sources["statements"] = bills
            except OVOEnergyAUApiClientAuthenticationError:
                raise
            except Exception as err:
                _LOGGER.debug("Failed to fetch statements: %s", type(err).__name__)
                failed_sources.append("statements")
                processed["statements"] = []
                processed["latest_bill"] = {}

            # 4d. Payments + refer-a-friend
            try:
                extras_source = await self._read_source(
                    "extras", lambda: self.client.get_account_extras(self.account_id)
                )
                extras = extras_source.data
            except OVOEnergyAUApiClientAuthenticationError:
                raise
            except Exception as err:
                _LOGGER.debug("Failed to fetch account extras: %s", type(err).__name__)
                extras_source = None
                extras = {}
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
            customer_id = None
            processed["account_balance"] = None
            processed["has_solar"] = None
            try:
                contact = await self._read_source("account", self._get_account)
                processed["account_balance"] = contact.data["customerOrientatedBalance"]
                processed["has_solar"] = contact.data["hasSolar"]
                customer_id = contact.data["customerId"]
                if isinstance(customer_id, str) and customer_id.strip():
                    self._sources["account"] = contact
                else:
                    failed_sources.append("account")
            except OVOEnergyAUApiClientAuthenticationError:
                raise
            except Exception as err:
                _LOGGER.debug("Failed to fetch contact info: %s", type(err).__name__)
                failed_sources.append("account")
                processed["account_balance"] = None
                processed["has_solar"] = None

            # 4f. Read-only Kaluza vehicle telemetry, preferences, schedules,
            # charge plan, and monthly device energy. `flex.hasOnboarded` is a
            # separate MyOVO feature flag and is not a reliable EV Control
            # indicator, so vehicle discovery must be probed independently.
            try:
                vehicles = await self._get_vehicles(customer_id)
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
            except OVOEnergyAUApiClientAuthenticationError:
                raise
            except Exception as err:
                if not self._vehicle_warning_active:
                    _LOGGER.warning("Vehicle data is unavailable: %s", type(err).__name__)
                    self._vehicle_warning_active = True
                else:
                    _LOGGER.debug("Vehicle data remains unavailable: %s", type(err).__name__)
                processed["vehicles"] = []
                processed["vehicle_status"] = "unavailable"
                if isinstance(err, OVOVehicleAuthorizationUnavailable):
                    processed["vehicle_issues"] = ["authorization"]
                elif isinstance(err, OVOVehicleCommunicationError | TimeoutError):
                    processed["vehicle_issues"] = ["communication"]
                else:
                    processed["vehicle_issues"] = ["fetch_error"]

            # 4g. Direct debit + current unbilled charge summary
            try:
                billing = await self._read_source(
                    "billing", lambda: self.client.get_billing_overview(self.account_id)
                )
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
            except OVOEnergyAUApiClientAuthenticationError:
                raise
            except Exception as err:
                _LOGGER.debug("Failed to fetch billing overview: %s", type(err).__name__)
                failed_sources.append("billing")
                processed["billing_information"] = {}
                processed["unbilled_charges"] = {}

            # 5. Usage info (timezone, meter type)
            try:
                usage = await self._read_source(
                    "usage_info", lambda: self.client.get_usage_info(self.account_id)
                )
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
            except OVOEnergyAUApiClientAuthenticationError:
                raise
            except Exception as err:
                _LOGGER.debug("Failed to fetch usage info: %s", type(err).__name__)
                failed_sources.append("usage_info")

            processed["failed_sources"] = failed_sources
            return processed

        except OVOEnergyAUApiClientAuthenticationError:
            raise ConfigEntryAuthFailed("OVO authentication was rejected") from None
        except OVOEnergyAUApiRateLimited as err:
            raise UpdateFailed("OVO rate limit reached", retry_after=err.retry_after) from None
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
