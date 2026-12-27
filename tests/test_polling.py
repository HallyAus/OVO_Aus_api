"""Exercise the coordinator on a controlled Sydney clock without network access."""

from datetime import UTC, datetime, timedelta
from unittest.mock import AsyncMock, MagicMock, Mock

import pytest

from custom_components.ovo_energy_au import tariffs
from custom_components.ovo_energy_au.api import OVOEnergyAUApiClientAuthenticationError
from custom_components.ovo_energy_au.const import AU_TIMEZONE, PLAN_EV, PLAN_FREE_3
from custom_components.ovo_energy_au.coordinator import (
    OVOEnergyAUDataUpdateCoordinator,
    TimestampDataUpdateCoordinator,
    UpdateFailed,
    dt_util,
)
from custom_components.ovo_energy_au.diagnostics import async_get_config_entry_diagnostics
from custom_components.ovo_energy_au.models import PlanConfig
from custom_components.ovo_energy_au.sensor import OVOHealthSensor

USAGE = ("get_interval_data", "get_hourly_data")
ACCOUNT = (
    "get_product_agreements",
    "get_statements",
    "get_account_extras",
    "get_contact_info",
    "get_billing_overview",
    "get_usage_info",
)
SOURCES = USAGE + ACCOUNT + ("get_vehicle_data",)


@pytest.fixture
def clock(monkeypatch):
    """Both HA and product selection must see the same instant, including DST folds."""
    now = datetime(2026, 12, 31, tzinfo=AU_TIMEZONE)
    monkeypatch.setattr(dt_util, "now", lambda tz=None: now.astimezone(tz or UTC))
    product_clock = Mock(wraps=datetime)
    product_clock.now.side_effect = dt_util.now
    monkeypatch.setattr(tariffs, "datetime", product_clock)

    def move(instant):
        nonlocal now
        now = instant.astimezone(AU_TIMEZONE)

    return move


def _client(account="account"):
    client = MagicMock()
    reading = {"periodFrom": "2026-12-30T12:00:00+11:00", "consumption": 2, "charge": {"type": "DEBIT", "value": 0.5}}
    client.get_interval_data = AsyncMock(return_value={"daily": {"export": [reading]}})
    client.get_hourly_data = AsyncMock(return_value={"export": [{**reading, "charge": None}]})
    client.get_product_agreements = AsyncMock(
        return_value={
            "productAgreements": [
                {
                    "product": {
                        "displayName": "The Free 3 Plan",
                        "standingChargeCentsPerDay": 0,
                        "unitRatesCentsPerKWH": {"peak": 36, "offPeak": 20},
                    }
                }
            ]
        }
    )
    client.get_statements = AsyncMock(return_value={"statements": []})
    client.get_account_extras = AsyncMock(
        return_value={
            "id": account,
            "payments": [],
            "flex": {"hasOnboarded": False},
            "raf": {"referralCode": "example", "totalEarned": 0, "referrals": []},
        }
    )
    client.get_contact_info = AsyncMock(
        return_value={
            "accounts": [
                {"id": "other", "customerId": "unrelated", "customerOrientatedBalance": 42},
                {"id": account, "customerId": f"customer-{account}", "customerOrientatedBalance": 0, "hasSolar": False},
            ]
        }
    )
    client.get_billing_overview = AsyncMock(
        return_value={
            "billingInformation": {"minimumDirectDebitAmount": 25},
            "unbilledCharges": {"billProgress": 0},
        }
    )
    client.get_usage_info = AsyncMock(return_value={"usageV2": {"meterType": "smart", "timezone": "Australia/Sydney"}})
    client.get_vehicle_data = AsyncMock(return_value=[])
    return client


def _counts(client):
    return {name: getattr(client, name).await_count for name in SOURCES}


async def _tick(coordinator):
    coordinator.data = await coordinator._async_update_data()
    return coordinator.data


@pytest.mark.parametrize("vehicles", [[], [{"id": "car"}]])
async def test_whole_day_per_account_budget(clock, vehicles):
    client = _client()
    client.get_vehicle_data.return_value = vehicles
    coordinator = OVOEnergyAUDataUpdateCoordinator(MagicMock(), client, "account")
    start = dt_util.now()
    for tick in range(288):
        clock(start + timedelta(minutes=5 * tick))
        data = await _tick(coordinator)
        assert not data["failed_sources"]
        assert data["vehicles"] == vehicles
        assert data["vehicle_status"] == ("available" if vehicles else "none_found")
    assert _counts(client) == {
        **dict.fromkeys(USAGE, 24),
        **dict.fromkeys(ACCOUNT, 4),
        "get_vehicle_data": 288 if vehicles else 1,
    }
    clock(start + timedelta(days=1))
    await _tick(coordinator)
    assert client.get_vehicle_data.await_count == (289 if vehicles else 2)


async def test_cache_hit_recalculates_without_claiming_a_fetch(clock):
    client = _client()
    coordinator = OVOEnergyAUDataUpdateCoordinator(MagicMock(), client, "account")
    first = await _tick(coordinator)
    start = dt_util.now(AU_TIMEZONE)
    clock(start + timedelta(minutes=5))
    # HA's TimestampDataUpdateCoordinator records each successful coordinator tick.
    coordinator.last_update_success_time = dt_util.now()
    coordinator.last_update_success = True
    again = await _tick(coordinator)
    assert first is not again and first["hourly"] is not again["hourly"]
    assert _counts(client) == dict.fromkeys(SOURCES, 1)
    assert again["referral"]["last_successful_update"] == start.isoformat()
    assert coordinator.hourly_last_success_time == start
    assert coordinator.vehicle_last_success_time is None
    entry = MagicMock(runtime_data=coordinator)
    entry.as_dict.return_value = {}
    diagnostics = await async_get_config_entry_diagnostics(MagicMock(), entry)
    for attrs in (OVOHealthSensor(coordinator).extra_state_attributes, diagnostics["coordinator"]):
        assert datetime.fromisoformat(attrs["last_successful_update"]) == start
        assert datetime.fromisoformat(attrs["hourly_last_successful_update"]) == start
        assert "customer-account" not in repr(attrs)
    clock(start + timedelta(hours=1))
    hourly = await _tick(coordinator)
    assert coordinator.hourly_last_success_time == dt_util.now()
    assert hourly["referral"]["last_successful_update"] == start.isoformat()


async def test_midnight_reselects_agreement_and_rolls_cached_interval_totals(clock):
    clock(datetime(2026, 12, 31, 23, 58, tzinfo=AU_TIMEZONE))
    client = _client()
    client.get_product_agreements.return_value["productAgreements"].append(
        {
            "fromDt": "2027-01-01",
            "product": {
                "displayName": "The EV Plan",
                "standingChargeCentsPerDay": 0,
                "unitRatesCentsPerKWH": {"peak": 42, "evOffPeak": 8},
            },
        }
    )
    coordinator = OVOEnergyAUDataUpdateCoordinator(MagicMock(), client, "account")
    first = await _tick(coordinator)
    assert first["bill_estimate"]["mtd_bill"] == 0.5
    assert coordinator.plan_config.plan_type == PLAN_FREE_3
    clock(datetime(2026, 12, 31, 13, 3, tzinfo=UTC))  # 00:03 in Sydney, 23:33 in Adelaide
    result = await _tick(coordinator)
    client.get_hourly_data.assert_awaited_with("account", "2026-12-24", "2027-01-01")
    assert _counts(client) == {**dict.fromkeys(SOURCES, 1), "get_hourly_data": 2}
    assert result["month_to_date"] == result["bill_estimate"] == {}
    assert result["last_month"]["grid_charge"] == 0.5
    assert coordinator.plan_config.plan_type == PLAN_EV
    assert coordinator.plan_config.peak_rate == 0.42
    assert tariffs.get_tariff_details(coordinator.plan_config, result, 0)["rate_cents_kwh"] == 8
    assert result["hourly"]["time_of_use"]["free"]["consumption"] == 2


@pytest.mark.parametrize(
    "start",
    [
        datetime(2026, 4, 4, 15, 30, tzinfo=UTC),  # Sydney repeats 02:30
        datetime(2026, 10, 3, 15, 30, tzinfo=UTC),  # Sydney skips 02:30
    ],
)
async def test_cache_age_is_elapsed_time_across_dst(clock, start):
    clock(start)
    client = _client()
    for row in (
        client.get_hourly_data.return_value["export"][0],
        client.get_interval_data.return_value["daily"]["export"][0],
    ):
        row["periodFrom"] = (start - timedelta(days=1)).isoformat()
    coordinator = OVOEnergyAUDataUpdateCoordinator(MagicMock(), client, "account")
    for minutes, expected in ((0, 1), (55, 1), (60, 2), (355, 3), (360, 3)):
        clock(start + timedelta(minutes=minutes))
        await _tick(coordinator)
        assert client.get_hourly_data.await_count == client.get_interval_data.await_count == expected
        assert client.get_contact_info.await_count == (1 if minutes < 360 else 2)


@pytest.mark.parametrize("manual", ["async_refresh", "async_request_refresh"])
async def test_manual_refresh_bypasses_every_cache_and_failed_sources_retry(clock, monkeypatch, manual):
    monkeypatch.setattr(TimestampDataUpdateCoordinator, manual, _tick, raising=False)
    client = _client()
    coordinator = OVOEnergyAUDataUpdateCoordinator(MagicMock(), client, "account")
    first = await _tick(coordinator)
    stamp = coordinator.hourly_last_success_time
    client.get_hourly_data.side_effect = TimeoutError()
    client.get_vehicle_data.side_effect = TimeoutError()
    client.get_account_extras.side_effect = TimeoutError()
    clock(dt_util.now() + timedelta(minutes=5))
    await getattr(coordinator, manual)()
    assert _counts(client) == dict.fromkeys(SOURCES, 2)
    assert coordinator.hourly_data_status == "stale"
    assert coordinator.hourly_last_success_time == stamp
    assert coordinator.data["referral"] == {**first["referral"], "data_status": "stale"}
    assert coordinator.data["vehicle_status"] == "unavailable"
    assert coordinator.vehicle_last_success_time is None

    for method in (client.get_hourly_data, client.get_vehicle_data, client.get_account_extras):
        method.side_effect = None
    client.get_vehicle_data.return_value = [{"id": "car", "battery_soc_percent": 32}]
    clock(dt_util.now() + timedelta(minutes=5))
    recovered = await _tick(coordinator)
    assert _counts(client) == {
        **dict.fromkeys(SOURCES, 2),
        "get_hourly_data": 3,
        "get_vehicle_data": 3,
        "get_account_extras": 3,
    }
    assert coordinator.hourly_last_success_time == coordinator.vehicle_last_success_time == dt_util.now()
    assert recovered["referral"]["last_successful_update"] == dt_util.now(AU_TIMEZONE).isoformat()
    assert recovered["vehicles"][0]["battery_soc_percent"] == 32
    clock(dt_util.now() + timedelta(minutes=5))
    client.get_vehicle_data.return_value = [{"id": "car", "battery_soc_percent": 37}]
    assert (await _tick(coordinator))["vehicles"][0]["battery_soc_percent"] == 37
    assert client.get_contact_info.await_count == 2
    client.get_vehicle_data.assert_awaited_with("account", "customer-account")


@pytest.mark.parametrize(
    ("source", "bad"),
    [
        ("get_interval_data", {}),
        ("get_interval_data", {"daily": {"export": []}}),
        ("get_interval_data", {"daily": {"export": [{"consumption": 5}]}}),
        ("get_hourly_data", {"export": []}),
        ("get_product_agreements", {"productAgreements": [{"product": {"displayName": "The EV Plan"}}]}),
        (
            "get_product_agreements",
            {
                "productAgreements": [
                    {
                        "product": {
                            "displayName": "The EV Plan",
                            "standingChargeCentsPerDay": 0,
                            "unitRatesCentsPerKWH": {"peak": "invalid", "feedInTariff": 5},
                        }
                    }
                ]
            },
        ),
        ("get_statements", {"statements": None}),
        ("get_statements", {"statements": [{}]}),
        ("get_account_extras", {"raf": {"referrals": []}, "payments": []}),
        ("get_billing_overview", {"billingInformation": {}, "unbilledCharges": None}),
        ("get_billing_overview", {"billingInformation": {}, "unbilledCharges": {}}),
        ("get_usage_info", {"usageV2": {}}),
        ("get_usage_info", {"usageV2": {"__typename": "UsageV2"}}),
        ("get_vehicle_data", [{}]),
    ],
)
async def test_invalid_or_partial_response_is_not_cached(clock, source, bad):
    client = _client()
    method = getattr(client, source)
    method.side_effect = [bad, method.return_value]
    coordinator = OVOEnergyAUDataUpdateCoordinator(MagicMock(), client, "account")
    await _tick(coordinator)
    if source == "get_interval_data":
        assert coordinator.interval_last_success_time is None
        assert "interval" in OVOHealthSensor(coordinator).extra_state_attributes["degraded_sources"]
    for _ in range(2):
        clock(dt_util.now() + timedelta(minutes=5))
        result = await _tick(coordinator)
        assert result["failed_sources"] == []
        assert result["referral"]["data_status"] == "fresh"
        assert coordinator.hourly_data_status == "fresh"
    assert _counts(client) == {**dict.fromkeys(SOURCES, 1), source: 2}


@pytest.mark.parametrize("source", ACCOUNT)
async def test_errors_only_retry_the_affected_account_request(clock, source):
    client = _client()
    method = getattr(client, source)
    method.side_effect = [TimeoutError(), method.return_value]
    coordinator = OVOEnergyAUDataUpdateCoordinator(MagicMock(), client, "account")
    first = await _tick(coordinator)
    if source == "get_contact_info":
        assert first["vehicle_status"] == "unavailable"
        client.get_vehicle_data.assert_not_awaited()
    clock(dt_util.now() + timedelta(minutes=5))
    result = await _tick(coordinator)
    assert _counts(client) == {**dict.fromkeys(SOURCES, 1), source: 2}
    assert not result["failed_sources"]
    assert result["vehicle_status"] == "none_found"


async def test_primary_outage_is_reported_and_authentication_is_never_swallowed(clock, monkeypatch):
    class ReauthRequired(Exception):
        pass

    monkeypatch.setattr("custom_components.ovo_energy_au.coordinator.ConfigEntryAuthFailed", ReauthRequired)
    client = _client()
    coordinator = OVOEnergyAUDataUpdateCoordinator(MagicMock(), client, "account")
    await _tick(coordinator)
    stamp = coordinator.interval_last_success_time
    clock(dt_util.now() + timedelta(hours=1))
    client.get_interval_data.side_effect = TimeoutError()
    with pytest.raises(UpdateFailed):
        await _tick(coordinator)
    assert coordinator.interval_last_success_time == stamp
    client.get_interval_data.side_effect = None
    client.get_hourly_data.side_effect = OVOEnergyAUApiClientAuthenticationError("rejected")
    clock(dt_util.now() + timedelta(minutes=5))
    with pytest.raises(ReauthRequired):
        await _tick(coordinator)
    assert client.get_interval_data.await_count == 3


async def test_independent_accounts_never_share_vehicle_or_account_data(clock):
    a, b = _client("a"), _client("b")
    b.get_contact_info.return_value["accounts"][-1]["customerOrientatedBalance"] = 7
    b.get_account_extras.return_value["raf"]["totalEarned"] = 20
    b.get_vehicle_data.return_value = [{"id": "car"}]
    ca = OVOEnergyAUDataUpdateCoordinator(MagicMock(), a, "a")
    cb = OVOEnergyAUDataUpdateCoordinator(MagicMock(), b, "b")
    for _ in range(2):
        left, right = await _tick(ca), await _tick(cb)
        assert (left["account_balance"], right["account_balance"]) == (0, 7)
        assert (left["referral"]["total_earned"], right["referral"]["total_earned"]) == (0, 20)
        assert left["vehicle_status"] == "none_found" and right["vehicle_status"] == "available"
        clock(dt_util.now() + timedelta(minutes=5))
    a.get_vehicle_data.assert_awaited_once_with("a", "customer-a")
    assert b.get_vehicle_data.await_count == 2
    b.get_vehicle_data.assert_awaited_with("b", "customer-b")
    assert b.get_contact_info.await_count == 1


@pytest.mark.parametrize("source", [method for method in ACCOUNT if method != "get_contact_info"])
async def test_reject_explicitly_mismatched_account_responses(clock, source):
    client = _client()
    method = getattr(client, source)
    method.side_effect = [{**method.return_value, "id": "other"}, method.return_value]
    coordinator = OVOEnergyAUDataUpdateCoordinator(MagicMock(), client, "account")
    first = await _tick(coordinator)
    assert first["failed_sources"] or first["payments_unavailable"]
    assert "other" not in str(first.get("product_agreements"))
    clock(dt_util.now() + timedelta(minutes=5))
    recovered = await _tick(coordinator)
    assert recovered["failed_sources"] == []
    assert not recovered["payments_unavailable"]
    assert method.await_count == 2


async def test_discovery_requires_a_matching_active_customer_even_after_a_cached_empty(clock):
    client = _client()
    coordinator = OVOEnergyAUDataUpdateCoordinator(MagicMock(), client, "account")
    await _tick(coordinator)
    clock(dt_util.now() + timedelta(hours=6))
    closed = {"id": "account", "customerId": "previous", "closed": True}
    client.get_contact_info.return_value = {"accounts": [closed, {"id": "other", "customerId": "other"}]}
    result = await _tick(coordinator)
    assert result["account_balance"] is None
    assert result["vehicle_status"] == "unavailable"
    assert "account" in result["failed_sources"]
    assert client.get_vehicle_data.await_count == 1
    clock(dt_util.now() + timedelta(minutes=5))
    client.get_contact_info.return_value = {"accounts": [{"id": "account", "customerId": "replacement"}]}
    client.get_vehicle_data.return_value = [{"id": "new"}]
    assert (await _tick(coordinator))["vehicle_status"] == "available"
    client.get_vehicle_data.assert_awaited_with("account", "replacement")


async def test_expired_product_is_replaced_before_six_hours_without_overwriting_manual_rates(clock):
    clock(datetime(2026, 12, 31, 23, 55, tzinfo=AU_TIMEZONE))
    client = _client()
    client.get_product_agreements.return_value["productAgreements"][0]["toDt"] = "2026-12-31"
    config = PlanConfig(plan_type=PLAN_FREE_3, off_peak_rate=0.11, rate_overrides=frozenset({"off_peak_rate"}))
    coordinator = OVOEnergyAUDataUpdateCoordinator(MagicMock(), client, "account", config, auto_detect_plan=False)
    await _tick(coordinator)
    client.get_product_agreements.return_value = {
        "productAgreements": [
            {
                "product": {
                    "displayName": "The EV Plan",
                    "standingChargeCentsPerDay": 150,
                    "unitRatesCentsPerKWH": {"peak": 45, "offPeak": 22},
                }
            }
        ]
    }
    clock(dt_util.now() + timedelta(minutes=5))
    result = await _tick(coordinator)
    assert client.get_product_agreements.await_count == 2
    assert config.plan_type == PLAN_FREE_3
    assert config.peak_rate == 0.45 and config.off_peak_rate == 0.11
    assert tariffs.get_tariff_details(config, result, 12)["rate_cents_kwh"] == 0
    assert result["hourly"]["time_of_use"]["free"]["consumption"] == 2
    assert result["last_month"]["grid_charge"] == 0.5


async def test_midnight_hourly_failure_keeps_history_but_resets_monthly_usage(clock):
    clock(datetime(2026, 12, 31, 23, 58, tzinfo=AU_TIMEZONE))
    client = _client()
    coordinator = OVOEnergyAUDataUpdateCoordinator(MagicMock(), client, "account")
    first = await _tick(coordinator)
    assert first["hourly"]["free_usage"]["consumption"] == 2
    stamp = coordinator.hourly_last_success_time
    clock(dt_util.now() + timedelta(minutes=5))
    client.get_hourly_data.side_effect = TimeoutError()
    stale = await _tick(coordinator)
    assert coordinator.hourly_data_status == "stale"
    assert coordinator.hourly_last_success_time == stamp
    assert stale["hourly"]["free_usage"]["consumption"] == 0
    assert stale["hourly"]["time_of_use"]["free"]["consumption"] == 2
    client.get_hourly_data.side_effect = None
    clock(dt_util.now() + timedelta(minutes=5))
    await _tick(coordinator)
    assert client.get_hourly_data.await_count == 3
    assert coordinator.hourly_data_status == "fresh"


async def test_statement_recovery_recalculates_cached_intervals_and_bill(clock):
    client = _client()
    client.get_statements.side_effect = [
        TimeoutError(),
        {
            "statements": [{"periodFrom": "2026-12-31", "issueDate": "2026-12-31"}],
        },
    ]
    coordinator = OVOEnergyAUDataUpdateCoordinator(MagicMock(), client, "account")
    assert (await _tick(coordinator))["bill_estimate"]["mtd_bill"] == 0.5
    clock(dt_util.now() + timedelta(minutes=5))
    result = await _tick(coordinator)
    assert coordinator.plan_config.billing_cycle_day == 31
    assert result["bill_estimate"] == result["month_to_date"] == {}
    assert result["last_month"]["grid_charge"] == 0.5
    assert client.get_interval_data.await_count == 1
    assert client.get_statements.await_count == 2


async def test_plan_recovery_reclassifies_cached_usage(clock):
    client = _client()
    client.get_product_agreements.side_effect = [TimeoutError(), client.get_product_agreements.return_value]
    coordinator = OVOEnergyAUDataUpdateCoordinator(MagicMock(), client, "account")
    first = await _tick(coordinator)
    assert first["hourly"]["time_of_use"]["other"]["consumption"] == 2
    stamp = coordinator.hourly_last_success_time
    clock(dt_util.now() + timedelta(minutes=5))
    result = await _tick(coordinator)
    assert result["hourly"]["time_of_use"]["free"]["consumption"] == 2
    assert coordinator.hourly_last_success_time == stamp
    assert client.get_hourly_data.await_count == 1
    assert client.get_product_agreements.await_count == 2


@pytest.mark.parametrize("fields", [{}, {"consumption": None}, {"consumption": False}, {"consumption": float("nan")}])
async def test_dated_placeholders_do_not_advance_usage_clocks_or_replace_hourly_readings(clock, fields):
    client = _client()
    coordinator = OVOEnergyAUDataUpdateCoordinator(MagicMock(), client, "account")
    start = dt_util.now()
    await _tick(coordinator)
    row = {"periodFrom": "2026-12-30T12:00:00+11:00", **fields}
    client.get_interval_data.side_effect = [{"daily": {"export": [row]}}, client.get_interval_data.return_value]
    client.get_hourly_data.side_effect = [{"export": [row]}, client.get_hourly_data.return_value]
    clock(start + timedelta(hours=1))
    result = await _tick(coordinator)
    assert "interval" in result["failed_sources"]
    assert result["daily"].get("grid_consumption") is None
    assert result["hourly"]["grid_total"] == 2
    assert coordinator.hourly_data_status == "stale"
    assert coordinator.interval_last_success_time == coordinator.hourly_last_success_time == start

    clock(start + timedelta(minutes=65))
    assert not (await _tick(coordinator))["failed_sources"]
    assert coordinator.interval_last_success_time == coordinator.hourly_last_success_time == dt_util.now()
    assert client.get_interval_data.await_count == client.get_hourly_data.await_count == 3


async def test_actual_zero_usage_remains_a_successful_read(clock):
    client = _client()
    client.get_interval_data.return_value["daily"]["export"][0]["consumption"] = 0
    client.get_hourly_data.return_value = {"solar": [{"periodFrom": "2026-12-30T12:00:00+11:00", "consumption": 0}]}
    coordinator = OVOEnergyAUDataUpdateCoordinator(MagicMock(), client, "account")
    start = dt_util.now()
    await _tick(coordinator)
    clock(start + timedelta(minutes=5))
    again = await _tick(coordinator)
    assert coordinator.interval_last_success_time == coordinator.hourly_last_success_time == start
    assert again["daily"]["grid_consumption"] == 0
    assert again["hourly"]["solar_total"] == 0
    assert coordinator.hourly_data_status == "fresh"
    client.get_interval_data.assert_awaited_once()
    client.get_hourly_data.assert_awaited_once()
