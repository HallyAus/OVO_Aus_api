"""Time-of-use regressions for unlabelled consumption and actual OVO charges."""

import pytest

from custom_components.ovo_energy_au.analytics.hourly import process_hourly_data
from custom_components.ovo_energy_au.models import PlanConfig


def reading(hour, cost=None, day=10):
    return {
        "periodFrom": f"2026-06-{day:02d}T{hour:02d}:00:00+10:00",
        "consumption": 1,
        "rates": None,
        "charge": {"value": cost, "type": "DEBIT"},
    }


def split(rows, plan="free_3", agreements=None):
    config = PlanConfig(plan_type=plan, peak_start_hour=13, peak_end_hour=21)
    return process_hourly_data({"export": rows}, config, agreements=agreements)["time_of_use"]


@pytest.mark.parametrize(("plan", "end"), [("free_3", 14), ("free_4", 15)])
def test_free_precedes_peak_even_when_windows_overlap(plan, end):
    rows = [reading(hour) for hour in range(10, end + 1)]
    tou = split(rows, plan)
    assert tou["free"]["consumption"] == end - 11
    assert tou["off_peak"]["consumption"] == 1
    assert tou["peak"]["consumption"] == 1
    assert sum(b["consumption"] for b in tou.values()) == len(rows)


def test_respect_explicit_rates_and_conflicting_charges():
    row = reading(12)
    row["rates"] = [{"type": "PEAK", "consumption": 1, "charge": {"value": 0.4}}]
    tou = split([row, reading(11, 0.2)])
    assert tou["peak"]["cost"] == 0.4
    assert tou["free"]["consumption"] == 0
    assert tou["other"]["consumption"] == 1


def test_plan_change_and_uncovered_dates():
    agreements = {"productAgreements": [
        {"fromDt": "2026-06-09", "toDt": "2026-06-09", "product": {"displayName": "Free 3"}},
        {"fromDt": "2026-06-10", "product": {"displayName": "Free 4"}},
    ]}
    tou = split([reading(14, day=d) for d in (8, 9, 10)], "free_4", agreements)
    assert tou["free"]["daily_breakdown"] == {"2026-06-10": 1}
    assert tou["other"]["consumption"] == 2


def test_missing_cost_never_looks_like_free_or_partial_total():
    tou = split([reading(15, 0.28), reading(16), reading(10, 0)])
    assert tou["peak"]["cost"] is None
    assert tou["off_peak"]["cost"] == 0
    assert split([reading(16, 0.231), reading(17, 0.235)])["peak"]["cost"] == 0.47
    assert split([reading(16, 0.231)])["off_peak"]["cost"] is None


def test_repeated_hour_and_split_rates_preserve_each_offset_and_actual_cost():
    rows = [reading(2), reading(2)]
    for row, offset in zip(rows, ["+11:00", "+10:00"], strict=True):
        row["periodFrom"] = "2026-04-05T02:00:00" + offset
        row["rates"] = [{"type": "OFF_PEAK", "consumption": 0.5,
                         "charge": {"value": 0.1}}] * 2
    bucket = split(rows)["off_peak"]
    assert bucket["daily_breakdown"] == {"2026-04-05": 2}
    assert bucket["hourly_breakdown"] == {
        "2026-04-05T02:00+11:00": 1, "2026-04-05T02:00+10:00": 1,
    }
    assert bucket["hours"] == 2
    assert bucket["cost"] == 0.4
