"""Home Assistant exposes time-of-use details without publishing invented costs."""

from homeassistant.helpers import entity_registry as er

from custom_components.ovo_energy_au.const import DOMAIN


async def test_tou_sensor_states(hass, client, loaded):
    row = client.get_hourly_data.return_value["export"][0]
    rate = {"type": "PEAK", "consumption": 1, "charge": None}
    row["rates"] = [rate]
    registry = er.async_get(hass)

    def state(key):
        entity = registry.async_get_entity_id("sensor", DOMAIN, f"fixture-account_tou_peak_{key}")
        return hass.states.get(entity)

    await loaded.async_refresh()
    await hass.async_block_till_done()
    assert state("cost").state == "unknown"
    usage = state("consumption")
    assert float(usage.state) == 1
    for attr in ("daily_breakdown", "hourly_breakdown"):
        assert list(usage.attributes[attr].values()) == [1]
    rate["charge"] = {"type": "DEBIT", "value": 0.21}
    await loaded.async_refresh()
    await hass.async_block_till_done()
    assert float(state("cost").state) == 0.21
    assert state("cost").attributes["unit_of_measurement"] == "AUD"
