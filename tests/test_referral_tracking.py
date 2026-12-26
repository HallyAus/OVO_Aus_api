"""Referral aggregates are local to an account and survive partial API outages."""

from datetime import UTC, datetime
from unittest.mock import MagicMock

import pytest

from custom_components.ovo_energy_au.account_extras import referral_snapshot
from custom_components.ovo_energy_au.api import OVOEnergyAUApiClientAuthenticationError
from custom_components.ovo_energy_au.coordinator import OVOEnergyAUDataUpdateCoordinator
from custom_components.ovo_energy_au.sensor import OVOReferralRecordsSensor, OVOReferralSensor
from tests.test_coordinator import _GOOD_HOURLY_DATA, _client_with_hourly_results

_GOOD = {
    "referralCode": "example123",
    "totalEarned": "42.75",
    "referrals": [{"status": "Pending"}, {"status": "PENDING"}, {"status": "private-value"}],
}


@pytest.mark.parametrize(
    "invalid",
    [
        {"totalEarned": None}, {"totalEarned": True}, {"totalEarned": "inf"},
        {"totalEarned": -100}, {"totalEarned": "nan"}, {"referralCode": "invalid@"},
        {"referrals": None}, {"referrals": {}}, {"referrals": [None]},
        {"referrals": [{"status": None}]}, {"referrals": [{"status": ""}]},
    ],
)
def test_invalid_snapshots(invalid):
    assert referral_snapshot({**_GOOD, **invalid}, datetime.now(UTC)) is None


@pytest.mark.asyncio
async def test_account_extras_preserves_last_verified_result_and_separates_failures(monkeypatch, advance_time):
    class ConfigEntryAuthFailed(Exception):
        pass

    monkeypatch.setattr('custom_components.ovo_energy_au.coordinator.ConfigEntryAuthFailed', ConfigEntryAuthFailed)
    payment = {"amount": 8.99, "type": "DIRECT_DEBIT", "date": "2026-10-01"}
    results = [
        {},
        {"payments": [None], "raf": _GOOD},
        {"payments": [payment], "raf": {"referrals": []}},
        {"id": "wrong-account", "raf": {**_GOOD, "totalEarned": 900}},
        TimeoutError(),
        {"payments": [], "raf": {**_GOOD, "referrals": [], "totalEarned": 0}},
        OVOEnergyAUApiClientAuthenticationError("test"),
    ]
    client = _client_with_hourly_results([_GOOD_HOURLY_DATA] * len(results))
    client.get_account_extras.side_effect = results
    coordinator = OVOEnergyAUDataUpdateCoordinator(MagicMock(), client, "example")
    records = OVOReferralRecordsSensor(coordinator)
    earnings = OVOReferralSensor(coordinator)
    coordinator.data = await coordinator._async_update_data()
    assert records.native_value is None
    assert earnings.native_value is None
    assert records.extra_state_attributes["data_status"] == "unknown"

    coordinator.data = await coordinator._async_update_data()
    assert coordinator.data["payments_unavailable"]
    assert records.native_value == 3
    assert earnings.native_value == 42.75
    assert records._attr_unique_id == "example_referral_records"
    assert earnings._attr_unique_id == "example_referral_earnings"
    assert records.extra_state_attributes["status_counts"] == {"PENDING": 2, "OTHER": 1}
    assert "private-value" not in str(coordinator.data["referral"])
    assert records.extra_state_attributes["data_status"] == "fresh"
    stamp = records.extra_state_attributes["last_successful_update"]
    assert datetime.fromisoformat(stamp).tzinfo is not None

    for step in range(3):
        coordinator.data = await coordinator._async_update_data()
        if step == 0:
            assert coordinator.data["latest_payment"] == payment
            assert not coordinator.data["payments_unavailable"]
        assert records.native_value == 3
        assert earnings.native_value == 42.75
        assert records.extra_state_attributes["last_successful_update"] == stamp
        assert earnings.extra_state_attributes["data_status"] == "stale"
        assert records.extra_state_attributes["data_status"] == "stale"

    coordinator.data = await coordinator._async_update_data()
    assert records.native_value == earnings.native_value == 0
    assert records.extra_state_attributes["data_status"] == "fresh"
    assert records.extra_state_attributes["status_counts"] == {}
    advance_time(hours=6)
    with pytest.raises(ConfigEntryAuthFailed):
        await coordinator._async_update_data()
