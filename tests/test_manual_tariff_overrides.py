"""Explicit rate overrides on pinned plans, including the issue #82 report."""

from datetime import date
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest

from custom_components.ovo_energy_au.config_flow import OptionsFlowHandler
from custom_components.ovo_energy_au.coordinator import OVOEnergyAUDataUpdateCoordinator
from custom_components.ovo_energy_au.models import PlanConfig
from custom_components.ovo_energy_au.tariffs import get_current_agreement, get_tariff_details
from tests.test_config_flow import _form_defaults, _install_form_schema
from tests.test_coordinator import _GOOD_HOURLY_DATA, _client_with_hourly_results


def _agreement(**rates):
    return {
        "productAgreements": [
            {
                "product": {
                    "displayName": "The Free 3 Plan",
                    "unitRatesCentsPerKWH": rates,
                }
            }
        ]
    }


async def _open_form(monkeypatch, options=None):
    _install_form_schema(monkeypatch)
    flow = OptionsFlowHandler()
    flow.config_entry = SimpleNamespace(
        data={"plan_type": "free_3", "off_peak_rate": 0.17},
        options=options or {},
        runtime_data=SimpleNamespace(
            plan_config=PlanConfig(plan_type="free_3"),
            data=_agreement(peak=40, offPeak=20),
        ),
    )
    result = await flow.async_step_init({"manual_override": True, "consolidate_devices": True})
    return flow, _form_defaults(result["data_schema"])


async def test_edited_off_peak_survives_reload_and_refresh(monkeypatch):
    flow, fields = await _open_form(monkeypatch)
    assert fields["off_peak_rate"] == 0.20
    # A refresh during editing must not pin the peak rate shown on the form.
    flow.config_entry.runtime_data.data = _agreement(peak=41, offPeak=21)
    fields.update(peak_start_hour=15, peak_end_hour=21, off_peak_rate=0.13)
    options = (await flow.async_step_manual_rates(fields))["data"]
    assert options["rate_overrides"] == ["off_peak_rate"]
    config = PlanConfig.from_dict({**flow.config_entry.data, **options})
    assert PlanConfig.from_dict(config.to_dict()) == config
    client = _client_with_hourly_results([_GOOD_HOURLY_DATA])
    client.get_product_agreements.return_value = _agreement(peak=42, offPeak=22)
    coordinator = OVOEnergyAUDataUpdateCoordinator(MagicMock(), client, "account", config, auto_detect_plan=False)
    data = await coordinator._async_update_data()
    assert config.off_peak_rate == 0.13
    assert config.peak_rate == 0.42
    current = get_tariff_details(config, data, 22)
    assert current["current_period"] == "Off-Peak"
    assert current["rate_aud_kwh"] == 0.13
    assert current["rate_cents_kwh"] == 13
    assert current["rate_source"] == "manual_override"
    assert current["rate_override"] == "off_peak_rate"
    assert get_tariff_details(config, {}, 22)["rate_aud_kwh"] == 0.13
    assert get_tariff_details(config, data, 16)["rate_aud_kwh"] == 0.42
    assert get_tariff_details(config, data, 12)["rate_aud_kwh"] == 0
    assert data["product_agreements"] == _agreement(peak=42, offPeak=22)


async def test_unchanged_legacy_rates_are_not_overrides(monkeypatch):
    legacy = {"plan_type": "free_3", "off_peak_rate": 0.13, "peak_start_hour": 15, "peak_end_hour": 21}
    plan = PlanConfig.from_dict(legacy)
    assert get_tariff_details(plan, _agreement(offPeak=20), 22)["rate_cents_kwh"] == 20
    assert get_tariff_details(plan, {}, 22)["rate_cents_kwh"] == 13
    flow, fields = await _open_form(monkeypatch, legacy)
    options = (await flow.async_step_manual_rates(fields))["data"]
    assert options["rate_overrides"] == []
    current = get_tariff_details(PlanConfig.from_dict(options), _agreement(offPeak=23), 22)
    assert current["rate_source"] == "ovo"
    assert current["rate_cents_kwh"] == 23
    assert "rate_override" not in current


async def test_reset_preserves_schedule_and_consolidation(monkeypatch):
    saved = {
        "plan_type": "free_3",
        "rate_overrides": ["off_peak_rate"],
        "off_peak_rate": 0.13,
        "billing_cycle_day": 23,
        "peak_start_hour": 15,
        "peak_end_hour": 21,
    }
    flow, fields = await _open_form(monkeypatch, saved)
    assert fields["off_peak_rate"] == 0.13
    keep = (await flow.async_step_manual_rates(fields))["data"]
    assert keep["rate_overrides"] == ["off_peak_rate"]
    flow, fields = await _open_form(monkeypatch, keep)
    options = (await flow.async_step_manual_rates({**fields, "reset_rates": True}))["data"]
    assert options["rate_overrides"] == []
    assert "off_peak_rate" not in options
    assert "reset_rates" not in options
    assert options["consolidate_devices"]
    assert options["billing_cycle_day"] == 23
    assert options["peak_start_hour"] == 15
    assert options["peak_end_hour"] == 21
    assert get_tariff_details(PlanConfig.from_dict(options), _agreement(offPeak=20), 22)["rate_cents_kwh"] == 20


@pytest.mark.parametrize(
    ("plan", "field", "hour", "price"),
    [("ev", "ev_rate", 2, 0.0), ("one", "flat_rate", 18, 0.2599), ("free_4", "peak_rate", 17, 0.38)],
)
async def test_manual_standard_and_ev_prices(monkeypatch, plan, field, hour, price):
    flow, fields = await _open_form(monkeypatch)
    options = (await flow.async_step_manual_rates({**fields, "plan_type": plan, field: price}))["data"]
    config = PlanConfig.from_dict(options)
    data = _agreement(standard=33, peak=40, evOffPeak=9, superOffPeak=17)
    details = get_tariff_details(config, data, hour)
    assert details["rate_aud_kwh"] == price
    assert details["rate_cents_kwh"] == pytest.approx(price * 100)
    assert get_tariff_details(config, data, 12)["rate_cents_kwh"] == (0 if plan == "free_4" else 17)


def test_select_agreement_for_historical_usage():
    old = {"fromDt": "2026-05-01", "toDt": "2026-06-01"}
    new = {"fromDt": "2026-06-01"}
    periods = {"productAgreements": [new, old]}
    assert get_current_agreement(periods, date(2026, 5, 31)) == old
    assert get_current_agreement(periods, date(2026, 6, 1)) == new
    assert get_current_agreement(periods, date(2026, 4, 1)) == {}
