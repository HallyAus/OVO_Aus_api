"""Verify Home Assistant accepts the read-only settings and capacity sensors."""

from homeassistant.helpers import entity_registry as er
from homeassistant.helpers.entity import EntityCategory

from custom_components.ovo_energy_au.const import DOMAIN


async def test_read_only_vehicle_settings_and_capacity_published(hass, client, loaded):
    client.get_vehicle_data.return_value = [{
        "id": "fixture-car",
        "status": "Registered",
        "battery_capacity_kwh": 75.2,
        "preferences": {"optimisation_type": "OVERNIGHT"},
        "charging_times": {"mode": "BASIC"},
    }]
    await loaded.async_refresh()
    await hass.async_block_till_done()
    registry = er.async_get(hass)

    def sensor_id(key):
        uid = f"fixture-account_vehicle_fixture-car_{key}"
        entity_id = registry.async_get_entity_id("sensor", DOMAIN, uid)
        assert entity_id is not None
        return entity_id

    for key, value in (("preferences", "OVERNIGHT"), ("schedule", "BASIC")):
        entity_id = sensor_id(key)
        assert registry.async_get(entity_id).entity_category == EntityCategory.DIAGNOSTIC
        assert hass.states.get(entity_id).state == value

    capacity = hass.states.get(sensor_id("battery_capacity"))
    assert float(capacity.state) == 75.2
    assert capacity.attributes["unit_of_measurement"] == "kWh"
    assert capacity.attributes["device_class"] == "energy_storage"
    assert capacity.attributes["state_class"] == "measurement"
