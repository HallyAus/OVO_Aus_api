"""Hourly data processing and time-of-use breakdown."""

from __future__ import annotations

import logging
from datetime import UTC, date, datetime, timedelta
from math import isfinite

from homeassistant.util import dt as dt_util

from ..const import AU_TIMEZONE, PLAN_FREE_3, PLAN_FREE_4
from ..models import PlanConfig
from ..tariffs import detect_plan_type, get_current_agreement
from ..time_utils import parse_ovo_datetime

_LOGGER = logging.getLogger(__name__)

# Map API charge types to internal TOU period keys
_CHARGE_TYPE_TO_PERIOD = {
    "PEAK": "peak",
    "OFF_PEAK": "off_peak",
    "SHOULDER": "shoulder",
    "DEBIT": "shoulder",
    "FREE": "free",
    "FREE_3": "free",
    "FREE_4": "free",
    "SUPER_OFFPEAK": "super_off_peak",
    "SUPER_OFF_PEAK": "super_off_peak",
    "EV_OFFPEAK": "ev_offpeak",
    "OTHER": "other",
}


def process_hourly_data(
    data: dict | None,
    plan_config: PlanConfig,
    start_date: date | None = None,
    end_date: date | None = None,
    *,
    agreements: dict | None = None,
) -> dict:
    """Process hourly data into entries, totals, TOU breakdown, and tracking.

    Unlike interval data, we keep ALL hourly entries for graphing.
    """
    if data is None:
        data = {}

    processed: dict = {
        "solar_entries": [],
        "grid_entries": [],
        "return_to_grid_entries": [],
        "solar_total": 0.0,
        "grid_total": 0.0,
        "return_to_grid_total": 0.0,
    }

    solar_raw = _filter_entries_by_date(
        data.get("solar", []) or [], start_date, end_date
    )
    export_raw = _filter_entries_by_date(
        data.get("export", []) or [], start_date, end_date
    )

    # Separate entries - store only needed fields
    # IMPORTANT: The API returns charge: null (not charge: {}) for hourly data,
    # so we must use `or {}` to handle the null case. The classic .get() gotcha:
    # entry.get("charge", {}) returns None when the key EXISTS with null value.
    for entry in solar_raw:
        charge = entry.get("charge") or {}
        processed["solar_entries"].append({
            "periodFrom": entry.get("periodFrom"),
            "periodTo": entry.get("periodTo"),
            "consumption": entry.get("consumption", 0) or 0,
            "charge": charge,
        })
        processed["solar_total"] += entry.get("consumption", 0) or 0

    for entry in export_raw:
        charge = entry.get("charge") or {}
        charge_type = charge.get("type", "DEBIT") if isinstance(charge, dict) else "DEBIT"
        consumption = entry.get("consumption", 0) or 0
        slim_entry = {
            "periodFrom": entry.get("periodFrom"),
            "periodTo": entry.get("periodTo"),
            "consumption": consumption,
            "charge": charge,
            "rates": entry.get("rates") or [],
        }
        if charge_type == "CREDIT":
            processed["return_to_grid_entries"].append(slim_entry)
            processed["return_to_grid_total"] += consumption
        else:
            processed["grid_entries"].append(slim_entry)
            processed["grid_total"] += consumption

    # Aggregate by rate type
    processed["hourly_rates_breakdown"] = _aggregate_hourly_rates(processed["grid_entries"])

    # Build timeline for analytics
    timeline = _build_timeline(processed)

    # Classify once so hourly, daily and seven-day totals always agree.
    _classify_grid_hours(timeline, plan_config, agreements)
    processed["time_of_use"] = _compute_tou_breakdown(timeline)

    # Free and EV usage tracking (Bug 1 fix: use AEST instead of UTC).
    # Use dt_util.now() so tests can freeze time via the HA mock; astimezone()
    # ensures month/year comparison always happens in Australian Eastern time
    # regardless of HA's configured timezone.
    now_aest = dt_util.now().astimezone(AU_TIMEZONE)
    _add_usage_tracking(processed, timeline, plan_config, now_aest)

    # Heatmap
    processed["hourly_heatmap"] = _compute_heatmap(timeline)

    # Peak 4-hour window
    processed["peak_4hour_window"] = _find_peak_window(timeline)

    return processed


def _filter_entries_by_date(
    entries: list[dict], start_date: date | None, end_date: date | None
) -> list[dict]:
    """Keep entries in an AU-local half-open date range."""
    if start_date is None and end_date is None:
        return entries

    filtered = []
    for entry in entries:
        timestamp = _parse_timestamp(entry.get("periodFrom", ""))
        if timestamp is None:
            continue
        entry_date = timestamp.date()
        if start_date is not None and entry_date < start_date:
            continue
        if end_date is not None and entry_date >= end_date:
            continue
        filtered.append(entry)
    return filtered


def _aggregate_hourly_rates(grid_entries: list[dict]) -> dict:
    """Aggregate grid entries by rate type."""
    aggregation: dict[str, dict] = {}
    for entry in grid_entries:
        rates_list = entry.get("rates") or []
        if not isinstance(rates_list, list):
            continue
        period_from = entry.get("periodFrom", "")
        for rate_entry in rates_list:
            if not isinstance(rate_entry, dict):
                continue
            rate_type = rate_entry.get("type")
            if not rate_type:
                continue

            if rate_type not in aggregation:
                aggregation[rate_type] = {"consumption": 0, "charge": 0, "hours": 0, "_seen_hours": set()}

            charge_obj = rate_entry.get("charge") or {}
            charge_value = _charge_amount(charge_obj) or 0

            aggregation[rate_type]["consumption"] += rate_entry.get("consumption", 0) or 0
            aggregation[rate_type]["charge"] += charge_value
            if period_from not in aggregation[rate_type]["_seen_hours"]:
                aggregation[rate_type]["_seen_hours"].add(period_from)
                aggregation[rate_type]["hours"] += 1

    for rt in aggregation:
        aggregation[rt]["consumption"] = round(aggregation[rt]["consumption"], 2)
        aggregation[rt]["charge"] = round(aggregation[rt]["charge"], 2)
        del aggregation[rt]["_seen_hours"]  # Clean up internal tracking

    return aggregation


def _charge_amount(charge: object) -> float | None:
    """Only a finite charge supplied by OVO is evidence of a dollar amount."""
    value = charge.get("value") if isinstance(charge, dict) else None
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not isfinite(value):
        return None
    return abs(value)


def _build_timeline(processed: dict) -> list[dict]:
    """Build a unified hourly timeline from solar and grid entries.

    Handles charge: null and rates: null from the API by using `or {}` / `or []`.
    When charge is null (common in hourly data), defaults to type=DEBIT, value=0.
    """
    timeline = []

    for entry in processed["solar_entries"]:
        ts = _parse_timestamp(entry.get("periodFrom", ""))
        if ts is None:
            continue
        charge = entry.get("charge") or {}
        timeline.append({
            "timestamp": ts,
            "hour": ts.hour,
            "consumption": entry.get("consumption", 0) or 0,
            "type": "solar",
            "charge_type": charge.get("type", "DEBIT") if isinstance(charge, dict) else "DEBIT",
            "charge_value": _charge_amount(charge) or 0,
        })

    for entry in processed["grid_entries"]:
        ts = _parse_timestamp(entry.get("periodFrom", ""))
        if ts is None:
            continue
        rates_list = entry.get("rates") or []
        charge = entry.get("charge") or {}

        if rates_list and isinstance(rates_list, list):
            for rate_entry in rates_list:
                if not isinstance(rate_entry, dict):
                    continue
                rate_charge = rate_entry.get("charge") or {}
                amount = _charge_amount(rate_charge)
                if amount is None and len(rates_list) == 1 and rate_entry.get("consumption") == entry["consumption"]:
                    amount = _charge_amount(charge)
                timeline.append({
                    "timestamp": ts,
                    "hour": ts.hour,
                    "consumption": rate_entry.get("consumption", 0) or 0,
                    "type": "grid",
                    "charge_type": rate_entry.get("type") or "OTHER",
                    "charge_value": amount or 0,
                    "charge_known": amount is not None,
                })
        else:
            # No rate breakdown. The OVO hourly API returns rates: null AND
            # charge: null, so there is no per-hour rate/cost signal at all —
            # entry-level charge.type is only a DEBIT/CREDIT direction, never a
            # TOU rate. Label this as unclassified grid usage ("other") so the
            # Free 3 peak/off-peak window split (_classify_grid_hours) can
            # re-bucket it by hour. Previously this defaulted to "DEBIT" ->
            # "shoulder", which silently broke the #63/#74 split on real data
            # (the split only re-buckets entries labelled "OTHER").
            timeline.append({
                "timestamp": ts,
                "hour": ts.hour,
                "consumption": entry.get("consumption", 0) or 0,
                "type": "grid",
                "charge_type": "OTHER",
                "charge_known": _charge_amount(charge) is not None,
                "charge_value": _charge_amount(charge) or 0,
            })

    timeline.sort(key=lambda x: x["timestamp"])
    return timeline


def _parse_timestamp(period_from: str) -> datetime | None:
    """Parse timestamps independently of the Home Assistant host timezone."""
    return parse_ovo_datetime(period_from)


def _classify_grid_hours(
    timeline: list[dict], plan: PlanConfig, agreements: dict | None,
) -> None:
    """Respect explicit rate labels and the agreement in effect on each date."""
    by_day: dict[date, str | None] = {}
    for row in timeline:
        if row["type"] != "grid" or row["charge_type"] != "OTHER":
            continue
        day = row["timestamp"].date()
        if day not in by_day:
            name: str | None = plan.plan_type
            if isinstance(agreements, dict) and agreements.get("productAgreements"):
                product = get_current_agreement(agreements, on_date=day).get("product")
                # Do not project today's schedule into a gap in contract history.
                name = detect_plan_type(product.get("displayName") or "") if isinstance(product, dict) else None
            by_day[day] = name
        active = by_day[day]
        if active is None:
            continue
        hour = row["hour"]
        free_end = {PLAN_FREE_3: 14, PLAN_FREE_4: 15}.get(active)
        if free_end and 11 <= hour < free_end:
            # A conflicting nonzero charge is not evidence of free usage.
            if not row["charge_value"]:
                row["charge_type"] = "FREE"
            continue
        if active != plan.plan_type or not plan.has_other_split_window:
            continue
        start, end = plan.peak_start_hour, plan.peak_end_hour
        if start is None or end is None:
            continue
        in_peak = start <= hour < end if start < end else hour >= start or hour < end
        row["charge_type"] = "PEAK" if in_peak else "OFF_PEAK"


def _compute_tou_breakdown(timeline: list[dict]) -> dict:
    """Aggregate imports without rounding individual charges or losing DST folds."""
    tou: dict[str, dict] = {
        period: {"consumption": 0.0, "cost": 0.0, "hours": 0,
                 "daily_breakdown": {}, "hourly_breakdown": {}}
        for period in ("peak", "shoulder", "off_peak", "super_off_peak", "ev_offpeak", "free", "other")
    }
    for row in timeline:
        if row["type"] != "grid" or row["charge_type"] == "CREDIT" or row["consumption"] <= 0:
            continue
        bucket = tou[_CHARGE_TYPE_TO_PERIOD.get(row["charge_type"], "other")]
        ts = row["timestamp"]
        day, hour = ts.date().isoformat(), ts.isoformat(timespec="minutes")
        for series, key in (("daily_breakdown", day), ("hourly_breakdown", hour)):
            bucket[series][key] = bucket[series].get(key, 0.0) + row["consumption"]
        bucket["consumption"] += row["consumption"]
        if not row["charge_known"]:
            bucket["cost"] = None
        elif bucket["cost"] is not None:
            bucket["cost"] += row["charge_value"]

    for bucket in tou.values():
        bucket["hours"] = len(bucket["hourly_breakdown"])
        bucket["consumption"] = round(bucket["consumption"], 2)
        if bucket["cost"] is not None:
            bucket["cost"] = round(bucket["cost"], 2) if bucket["hours"] else None
        for series in ("daily_breakdown", "hourly_breakdown"):
            bucket[series] = {key: round(value, 6) for key, value in bucket[series].items()}
    return tou


def _add_usage_tracking(
    processed: dict,
    timeline: list[dict],
    plan_config: PlanConfig,
    now_aest: datetime,
) -> None:
    """Add free usage and EV usage tracking (MTD, weekly, yearly)."""
    current_month = now_aest.month
    current_year = now_aest.year
    seven_days_ago = now_aest - timedelta(days=7)

    free_mtd = {"consumption": 0.0, "cost_saved": 0.0, "hours": 0}
    ev_mtd = {"consumption": 0.0, "cost": 0.0, "cost_saved": 0.0, "hours": 0}
    ev_weekly = {"consumption": 0.0, "cost": 0.0, "cost_saved": 0.0, "hours": 0}
    ev_yearly = {"consumption": 0.0, "cost": 0.0, "cost_saved": 0.0, "hours": 0}

    for entry in timeline:
        if entry.get("type") != "grid":
            continue
        # Convert entry timestamps to AEST before comparing (Bug 1 fix)
        ts = entry["timestamp"].astimezone(AU_TIMEZONE) if entry["timestamp"].tzinfo else entry["timestamp"]
        charge_type = entry.get("charge_type", "DEBIT")
        consumption = entry["consumption"]
        charge_value = abs(entry.get("charge_value", 0))
        is_current_month = ts.month == current_month and ts.year == current_year

        # Free usage (MTD)
        is_free_period = charge_type in ["FREE", "FREE_3", "FREE_4"] or (
            charge_type in ["SUPER_OFFPEAK", "SUPER_OFF_PEAK"]
            and plan_config.plan_type in [PLAN_FREE_3, PLAN_FREE_4]
            and charge_value == 0
        )
        if is_free_period and is_current_month:
            free_mtd["consumption"] += consumption
            free_mtd["hours"] += 1
            free_mtd["cost_saved"] += consumption * plan_config.shoulder_rate

        # EV tracking
        if charge_type == "EV_OFFPEAK":
            savings = consumption * (plan_config.off_peak_rate - plan_config.ev_rate)
            if is_current_month:
                ev_mtd["consumption"] += consumption
                ev_mtd["cost"] += charge_value
                ev_mtd["hours"] += 1
                ev_mtd["cost_saved"] += savings
            if ts >= seven_days_ago:
                ev_weekly["consumption"] += consumption
                ev_weekly["cost"] += charge_value
                ev_weekly["hours"] += 1
                ev_weekly["cost_saved"] += savings
            if ts.year == current_year:
                ev_yearly["consumption"] += consumption
                ev_yearly["cost"] += charge_value
                ev_yearly["hours"] += 1
                ev_yearly["cost_saved"] += savings

    def _round_tracking(d: dict) -> None:
        for k in d:
            if isinstance(d[k], float):
                d[k] = round(d[k], 2)

    _round_tracking(free_mtd)
    _round_tracking(ev_mtd)
    _round_tracking(ev_weekly)
    _round_tracking(ev_yearly)

    processed["free_usage"] = free_mtd
    processed["ev_usage"] = ev_mtd
    processed["ev_usage_weekly"] = ev_weekly
    processed["ev_usage_monthly"] = ev_mtd.copy()  # Bug 4 fix: avoid aliasing same dict
    processed["ev_usage_yearly"] = ev_yearly


def _compute_heatmap(timeline: list[dict]) -> dict:
    """Compute day-of-week x hour average consumption heatmap."""
    # First aggregate consumption per unique (date, hour) to avoid double-counting (Bug 3 fix)
    hour_totals: dict[tuple[str, int], float] = {}
    for entry in timeline:
        ts = entry["timestamp"]
        date_str = ts.strftime("%Y-%m-%d")
        hour = ts.hour
        key = (date_str, hour)
        hour_totals[key] = hour_totals.get(key, 0) + entry["consumption"]

    # Now build day-of-week averages from deduplicated hourly totals
    buckets: dict[str, dict[int, dict[str, float]]] = {}
    for (date_str, hour), consumption in hour_totals.items():
        day_name = datetime.strptime(date_str, "%Y-%m-%d").strftime("%A")
        if day_name not in buckets:
            buckets[day_name] = {}
        if hour not in buckets[day_name]:
            buckets[day_name][hour] = {"total": 0.0, "count": 0}
        buckets[day_name][hour]["total"] += consumption
        buckets[day_name][hour]["count"] += 1

    return {
        day: {
            hour: round(data["total"] / data["count"], 2) if data["count"] > 0 else 0
            for hour, data in hours.items()
        }
        for day, hours in buckets.items()
    }


def _find_peak_window(timeline: list[dict]) -> dict | None:
    """Find the peak 4-hour consumption window."""
    if len(timeline) < 4:
        return None

    # Pre-aggregate by hour to avoid double-counting (Bug 2 fix)
    hourly_totals = {}
    for entry in timeline:
        ts = entry["timestamp"]
        # Local clock labels can repeat or skip an hour. Compare instants
        # in UTC while keeping the original Sydney labels for display.
        hour_key = ts.astimezone(UTC).replace(minute=0, second=0, microsecond=0)
        if hour_key not in hourly_totals:
            hourly_totals[hour_key] = {
                "timestamp": ts.replace(minute=0, second=0, microsecond=0),
                "hour": ts.hour,
                "consumption": 0,
            }
        hourly_totals[hour_key]["consumption"] += entry["consumption"]

    sorted_hours = sorted(hourly_totals)

    if len(sorted_hours) < 4:
        return None

    max_consumption = 0
    peak_window = None
    for i in range(len(sorted_hours) - 3):
        # Skip windows spanning data gaps — they aren't a real 4-hour block
        if sorted_hours[i + 3] - sorted_hours[i] != timedelta(hours=3):
            continue
        window = [hourly_totals[key] for key in sorted_hours[i:i + 4]]
        total = sum(h["consumption"] for h in window)
        if total > max_consumption:
            max_consumption = total
            peak_window = {
                "start_time": window[0]["timestamp"].strftime("%Y-%m-%d %H:%M"),
                "end_time": window[3]["timestamp"].strftime("%Y-%m-%d %H:%M"),
                "start_hour": window[0]["hour"],
                "total_consumption": round(total, 2),
                "hourly_breakdown": [
                    {"hour": h["timestamp"].strftime("%H:%M"), "consumption": round(h["consumption"], 2)}
                    for h in window
                ],
            }
    return peak_window
