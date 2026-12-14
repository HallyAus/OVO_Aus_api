"""Verify real HA referral state, safe status groups and outage recovery."""

from homeassistant.helpers import entity_registry as er

from custom_components.ovo_energy_au.const import DOMAIN


async def test_referral_records_preserve_the_last_verified_update(hass, client, loaded):
    registry = er.async_get(hass)
    records = registry.async_get_entity_id("sensor", DOMAIN, "fixture-account_referral_records")
    earnings = registry.async_get_entity_id("sensor", DOMAIN, "fixture-account_referral_earnings")
    assert hass.states.get(records).state == "unknown"
    data = {
        "id": "fixture-account",
        "payments": [],
        "raf": {
            "referralCode": "fixture",
            "totalEarned": 15.25,
            "referrals": [{"status": "ACTIVE"}, {"status": "private upstream data"}],
        },
    }
    client.get_account_extras.return_value = data
    await loaded.async_refresh()
    await hass.async_block_till_done()
    verified = hass.states.get(records)
    assert verified.state == "2"
    assert verified.attributes["status_counts"] == {"ACTIVE": 1, "OTHER": 1}
    assert "private upstream data" not in str(verified.attributes)
    assert float(hass.states.get(earnings).state) == 15.25

    client.get_account_extras.return_value = {"raf": {"referrals": None}}
    await loaded.async_refresh()
    await hass.async_block_till_done()
    stale = hass.states.get(records)
    assert stale.state == "2"
    assert stale.attributes["data_status"] == "stale"
    assert stale.attributes["last_successful_update"] == verified.attributes["last_successful_update"]
    assert float(hass.states.get(earnings).state) == 15.25

    client.get_account_extras.return_value = data
    await loaded.async_refresh()
    await hass.async_block_till_done()
    assert hass.states.get(records).attributes["data_status"] == "fresh"
