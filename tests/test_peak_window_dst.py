"""Four elapsed hours must survive the Sydney clock changes."""

from custom_components.ovo_energy_au.analytics.hourly import process_hourly_data
from custom_components.ovo_energy_au.models import PlanConfig


def _peak(day, hours):
    rows = [
        {"periodFrom": f"{day}T{hour:02d}:00:00Z", "consumption": 1}
        for hour in hours
    ]
    result = process_hourly_data({"export": rows}, PlanConfig())
    return result["peak_4hour_window"]


def test_autumn_repeated_hour_is_two_intervals():
    peak = _peak("2026-04-04", [17, 16, 15, 14, 13])
    assert peak["total_consumption"] == 4
    assert [row["hour"] for row in peak["hourly_breakdown"]] == [
        "00:00", "01:00", "02:00", "02:00"
    ]


def test_spring_skipped_hour_is_contiguous():
    peak = _peak("2026-10-03", [14, 15, 16, 17])
    assert peak["total_consumption"] == 4
    assert [row["hour"] for row in peak["hourly_breakdown"]] == [
        "00:00", "01:00", "03:00", "04:00"
    ]


def test_autumn_missing_second_hour_is_a_real_gap():
    assert _peak("2026-04-04", [13, 14, 15, 17]) is None


def test_multiple_readings_in_one_hour_still_combine():
    peak = _peak("2026-07-01", [13, 14, 14, 15, 16])
    assert peak["total_consumption"] == 5
    assert peak["hourly_breakdown"][1]["consumption"] == 2
