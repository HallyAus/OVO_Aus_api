"""Exercise actual HA timer and action paths with synthetic account responses."""

from datetime import UTC, datetime, timedelta
from unittest.mock import patch

import pytest
from homeassistant.helpers import entity_registry as er
from homeassistant.helpers.entity_component import async_update_entity
from pytest_homeassistant_custom_component.common import async_fire_time_changed

from custom_components.ovo_energy_au.const import AU_TIMEZONE, DOMAIN


@pytest.mark.parametrize("disabled", [False, True])
async def test_timer_reuses_sources_and_service_forces_discovery(hass, freezer, client, entry, disabled):
    start = datetime(2026, 12, 7, 9, 0, tzinfo=AU_TIMEZONE)
    freezer.move_to(start.astimezone(UTC))
    hass.config_entries.async_update_entry(entry, pref_disable_polling=disabled)
    reading = {"periodFrom": "2026-12-06T11:00:00+11:00", "consumption": 1, "charge": None}
    client.get_interval_data.return_value = {"daily": {"export": [reading]}}
    client.get_hourly_data.return_value = {"export": [reading]}
    client.get_product_agreements.return_value["productAgreements"][0]["product"]["standingChargeCentsPerDay"] = 90
    client.get_statements.return_value = {"statements": []}
    client.get_account_extras.return_value = {
        "payments": [],
        "raf": {"referralCode": "example", "referrals": [], "totalEarned": 0},
    }
    client.get_usage_info.return_value = {"usageV2": {"meterType": "smart"}}
    client.get_billing_overview.return_value = {
        "billingInformation": {"minimumDirectDebitAmount": 25},
        "unbilledCharges": {"billProgress": 0},
    }
    sources = (
        client.get_interval_data,
        client.get_hourly_data,
        client.get_product_agreements,
        client.get_statements,
        client.get_account_extras,
        client.get_contact_info,
        client.get_billing_overview,
        client.get_usage_info,
        client.get_vehicle_data,
    )

    with patch("custom_components.ovo_energy_au.OVOEnergyAUApiClient", return_value=client):
        assert await hass.config_entries.async_setup(entry.entry_id)
        try:
            await hass.async_block_till_done()
            coordinator = entry.runtime_data
            health = er.async_get(hass).async_get_entity_id("sensor", DOMAIN, "fixture-account_integration_health")
            initial = hass.states.get(health).attributes
            assert initial["vehicle_status"] == "none_found"
            tick = coordinator.last_update_success_time

            now = start + timedelta(minutes=5, seconds=1)
            freezer.move_to(now.astimezone(UTC))
            async_fire_time_changed(hass, now)
            await hass.async_block_till_done()
            assert (coordinator.last_update_success_time == tick) is disabled
            attrs = hass.states.get(health).attributes
            assert attrs["last_successful_update"] == initial["last_successful_update"]
            assert attrs["hourly_last_successful_update"] == initial["hourly_last_successful_update"]
            assert [method.await_count for method in sources] == [1] * len(sources)

            client.get_vehicle_data.return_value = [{"id": "linked", "battery_soc_percent": 60}]
            for expected in (2, 3):
                await hass.services.async_call(DOMAIN, "refresh_data", {}, blocking=True)
                await hass.async_block_till_done()
                assert [method.await_count for method in sources] == [expected] * len(sources)
            assert hass.states.get(health).attributes["vehicle_status"] == "available"
            assert datetime.fromisoformat(hass.states.get(health).attributes["last_successful_update"]) == now
            client.get_vehicle_data.assert_awaited_with("fixture-account", "fixture-customer")

            # Exercise the same helper as homeassistant.update_entity after its debounce.
            later = now + timedelta(seconds=15)
            freezer.move_to(later.astimezone(UTC))
            async_fire_time_changed(hass, later)
            await hass.async_block_till_done()
            await async_update_entity(hass, health)
            await hass.async_block_till_done()
            assert [method.await_count for method in sources] == [4] * len(sources)
        finally:
            await hass.config_entries.async_unload(entry.entry_id)
            await hass.async_block_till_done()
