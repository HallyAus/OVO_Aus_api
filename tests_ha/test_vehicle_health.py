"""Registry-backed vehicle discovery, loss and recovery in Home Assistant."""

from homeassistant.helpers import entity_registry as er

from custom_components.ovo_energy_au.const import DOMAIN


async def test_known_vehicle_missing_on_reload_recovers_without_new_entities(hass, entry, client, loaded):
    registry = er.async_get(hass)
    vehicle = {"id": "8f741258daab1221", "status": "Registered", "battery_soc_percent": 56}
    client.get_vehicle_data.return_value = [vehicle]
    await loaded.async_refresh()
    await hass.async_block_till_done()
    status_uid = f"fixture-account_vehicle_{vehicle['id']}_status"
    status = registry.async_get_entity_id("sensor", DOMAIN, status_uid)
    health = registry.async_get_entity_id("sensor", DOMAIN, "fixture-account_integration_health")
    assert hass.states.get(status).state == "Registered"
    client.get_vehicle_data.return_value = []
    assert await hass.config_entries.async_reload(entry.entry_id)
    await hass.async_block_till_done()
    attrs = hass.states.get(health).attributes
    assert attrs["vehicle_status"] == "missing"
    assert "vehicles" in attrs["degraded_sources"]
    assert vehicle["id"] not in repr(attrs)
    client.get_vehicle_data.return_value = [vehicle]
    await entry.runtime_data.async_refresh()
    await hass.async_block_till_done()
    assert registry.async_get_entity_id("sensor", DOMAIN, status_uid) == status
    assert hass.states.get(status).state == "Registered"
    assert hass.states.get(health).attributes["vehicle_status"] == "available"
