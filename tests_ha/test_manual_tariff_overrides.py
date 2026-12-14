"""Regression for issue #82 through the HA options flow and published states."""

from datetime import datetime

from homeassistant.helpers import entity_registry as er

from custom_components.ovo_energy_au.const import AU_TIMEZONE, DOMAIN


async def test_off_peak_override_reloads_and_survives_refresh(hass, freezer, client, entry, loaded):
    await hass.config.async_set_time_zone("Australia/Sydney")
    freezer.move_to(datetime(2026, 11, 2, 22, tzinfo=AU_TIMEZONE))
    rates = {"peak": 40, "offPeak": 20}
    client.get_product_agreements.return_value = {
        "productAgreements": [{"product": {"displayName": "The Free 3 Plan", "unitRatesCentsPerKWH": rates}}]
    }
    await loaded.async_refresh()
    await hass.async_block_till_done()

    options = hass.config_entries.options
    initial = await options.async_init(entry.entry_id)
    form = await options.async_configure(
        initial["flow_id"], user_input={"manual_override": True, "consolidate_devices": False}
    )
    assert form["step_id"] == "manual_rates"
    await options.async_configure(
        form["flow_id"],
        user_input={
            "plan_type": "free_3",
            "billing_cycle_day": 1,
            "peak_start_hour": 15,
            "peak_end_hour": 21,
            "off_peak_rate": 0.13,
        },
    )
    await hass.async_block_till_done()
    assert list(entry.options["rate_overrides"]) == ["off_peak_rate"]
    rates.update(peak=42, offPeak=22)
    await entry.runtime_data.async_refresh()
    await hass.async_block_till_done()

    def state(key):
        entity_id = er.async_get(hass).async_get_entity_id("sensor", DOMAIN, f"fixture-account_{key}")
        return hass.states.get(entity_id)

    assert state("current_tariff_period").state == "Off-Peak"
    price = state("current_electricity_price")
    assert float(price.state) == 0.13
    assert price.attributes["rate_source"] == "manual_override"
    assert price.attributes["rate_override"] == "off_peak_rate"
    assert price.attributes["rate_cents_kwh"] == 13
    assert state("plan_information").attributes["off_peak_cents_kwh"] == 22
    assert entry.runtime_data.plan_config.peak_rate == 0.42
