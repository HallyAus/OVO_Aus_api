"""Regressions for tariff totals and bill projections."""

from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest

from custom_components.ovo_energy_au.analytics.interval import process_interval_data
from custom_components.ovo_energy_au.coordinator import OVOEnergyAUDataUpdateCoordinator
from custom_components.ovo_energy_au.sensor import OVOPlanSensor, OVORateBreakdownSensor


@pytest.mark.parametrize("period", ["daily", "monthly", "yearly", "all_time"])
def test_rate_totals_include_all_import_lines_and_exclude_export(period):
    """Include repeat tariffs and every purchase rate in all four breakdowns."""
    timestamp = "2026-03-19T00:00:00Z"
    readings = {
        "export": [
            {
                "periodFrom": timestamp,
                "consumption": 20,
                "charge": {"type": "DEBIT", "value": 5.3},
                "rates": [
                    {"type": "PEAK", "consumption": 7, "charge": {"value": 2.8}, "percentOfTotal": None},
                    {"type": "SHOULDER", "consumption": 4, "charge": {"value": 1}},
                    {"type": "EV_OFFPEAK", "consumption": 6, "charge": {"value": 0.3}},
                    {"type": "PEAK", "consumption": 3, "charge": {"value": 1.2}},
                ],
            },
            {
                "periodFrom": timestamp,
                "consumption": 8,
                "charge": {"type": "CREDIT", "value": -0.8},
                "rates": [{"type": "OTHER", "consumption": 8, "charge": {"value": -0.8}}],
            },
        ],
    }
    data = process_interval_data({"monthly" if period == "all_time" else period: readings})
    coordinator = SimpleNamespace(account_id="account", data=data, last_update_success_time=1)
    sensor = OVORateBreakdownSensor(coordinator, period, period)

    assert data[period]["rate_breakdown"]["PEAK"]["consumption"] == 10
    if period != "all_time":
        assert data[period]["rate_breakdown"]["PEAK"]["percent"] == 50
    assert sensor.native_value == 20
    assert sensor.extra_state_attributes["total_cost"] == 5.3
    assert sensor.extra_state_attributes["ev_offpeak_kwh"] == 6
    assert sensor.extra_state_attributes["other_kwh"] == 0


def _estimate_data(product):
    return {
        "month_to_date": {"days": 10, "grid_charge": 30},
        "product_agreements": {"productAgreements": [{"product": product}]},
    }


@pytest.mark.parametrize("value", [None, True, False, "bad", -1, float("inf"), float("nan")])
def test_invalid_standing_charge_is_never_presented_as_free(value):
    coordinator = OVOEnergyAUDataUpdateCoordinator(MagicMock(), MagicMock(), "account")
    data = _estimate_data({"standingChargeCentsPerDay": value})
    coordinator._apply_bill_estimate(data)
    coordinator.data = data

    assert data["bill_estimate"] == {}
    assert "standing_charge_cents_per_day" not in OVOPlanSensor(coordinator).extra_state_attributes


def test_estimate_requires_supply_charge_and_recovers_with_explicit_zero():
    """An agreement outage must not quietly remove the daily supply cost."""
    coordinator = OVOEnergyAUDataUpdateCoordinator(MagicMock(), MagicMock(), "account")
    data = _estimate_data({"standingChargeCentsPerDay": 150})
    coordinator._apply_bill_estimate(data)
    assert data["bill_estimate"]["mtd_bill"] == 45
    assert data["bill_estimate"]["projected_bill"] == 139.50

    for unavailable in (None, {"productAgreements": []}, {"productAgreements": [{"product": {}}]}):
        data["product_agreements"] = unavailable
        coordinator._apply_bill_estimate(data)
        assert data["bill_estimate"] == {}

    data = _estimate_data({"standingChargeCentsPerDay": 0})
    coordinator._apply_bill_estimate(data)
    coordinator.data = data
    assert data["bill_estimate"]["mtd_bill"] == 30
    assert data["bill_estimate"]["projected_bill"] == 93
    assert OVOPlanSensor(coordinator).extra_state_attributes["standing_charge_cents_per_day"] == 0
