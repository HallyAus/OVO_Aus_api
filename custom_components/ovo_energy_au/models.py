"""Data models for OVO Energy Australia integration."""

from __future__ import annotations

from dataclasses import dataclass
from typing import TypedDict

from .const import CONF_RATE_OVERRIDES, RATE_FIELDS


class RateBreakdownEntry(TypedDict, total=False):
    """A single rate type's breakdown data."""

    consumption: float
    charge: float
    percent: float
    available: bool


class DailyEntry(TypedDict, total=False):
    """A single day's energy data."""

    date: str
    day_name: str
    day: int
    month: int
    year: int
    solar_consumption: float
    solar_charge: float
    grid_consumption: float
    grid_charge: float
    return_to_grid: float
    return_to_grid_charge: float
    periodFrom: str
    periodTo: str
    grid_rates_kwh: dict[str, float]
    grid_rates_aud: dict[str, float]


class PeriodData(TypedDict, total=False):
    """Processed data for a time period (daily/monthly/yearly)."""

    solar_consumption: float
    solar_charge: float
    solar_latest: dict
    grid_consumption: float
    grid_charge: float
    grid_latest: dict
    return_to_grid: float
    return_to_grid_charge: float
    rate_breakdown: dict[str, RateBreakdownEntry]
    solar_daily_breakdown: list[dict]
    grid_daily_breakdown: list[dict]
    return_daily_breakdown: list[dict]
    solar_daily_avg: float
    solar_daily_max: float
    solar_charge_daily_avg: float


class TOUPeriodData(TypedDict):
    """Time-of-use period data."""

    consumption: float
    cost: float
    hours: int


class EVUsageData(TypedDict):
    """EV usage tracking data."""

    consumption: float
    cost: float
    cost_saved: float
    hours: int


class WeekComparisonData(TypedDict, total=False):
    """Week-over-week comparison."""

    this_week_solar: float
    last_week_solar: float
    solar_change: float
    solar_change_pct: float
    this_week_grid: float
    last_week_grid: float
    grid_change: float
    grid_change_pct: float
    this_week_cost: float
    last_week_cost: float
    cost_change: float
    cost_change_pct: float


class SelfSufficiencyData(TypedDict):
    """Solar self-sufficiency metrics."""

    score: float
    solar_kwh: float
    self_consumed_kwh: float
    exported_kwh: float
    grid_kwh: float
    total_kwh: float
    period_days: int


class ReturnToGridAnalysis(TypedDict):
    """Return-to-grid value analysis."""

    export_kwh: float
    export_credit: float
    export_rate_per_kwh: float
    purchase_rate_per_kwh: float
    rate_difference: float
    potential_savings: float
    actual_credit: float
    opportunity_cost: float


@dataclass
class PlanConfig:
    """User's energy plan configuration."""

    plan_type: str = "basic"
    peak_rate: float = 0.35
    shoulder_rate: float = 0.25
    off_peak_rate: float = 0.18
    ev_rate: float = 0.06
    flat_rate: float = 0.28
    # User-configured window for splitting OTHER usage into peak/off-peak
    # (Free 3 plans report TOU usage as OTHER). None or start == end disables it.
    peak_start_hour: int | None = None
    peak_end_hour: int | None = None
    # Day of the month the OVO billing cycle starts (1-31). 1 = calendar month.
    # Drives cycle-aware month-to-date, last-cycle and bill-projection figures.
    billing_cycle_day: int = 1
    # None preserves older pinned plans' stored fallback rates. An empty set
    # explicitly selects automatic prices for a manually selected schedule.
    rate_overrides: frozenset[str] | None = None

    @property
    def has_other_split_window(self) -> bool:
        """Whether a valid peak window is configured for splitting OTHER usage."""
        return (
            self.peak_start_hour is not None
            and self.peak_end_hour is not None
            and self.peak_start_hour != self.peak_end_hour
        )

    @classmethod
    def from_dict(cls, data: dict) -> PlanConfig:
        """Create from a dictionary."""
        overrides = data.get(CONF_RATE_OVERRIDES)
        return cls(
            plan_type=data.get("plan_type", "basic"),
            peak_rate=data.get("peak_rate", 0.35),
            shoulder_rate=data.get("shoulder_rate", 0.25),
            off_peak_rate=data.get("off_peak_rate", 0.18),
            ev_rate=data.get("ev_rate", 0.06),
            flat_rate=data.get("flat_rate", 0.28),
            peak_start_hour=data.get("peak_start_hour"),
            peak_end_hour=data.get("peak_end_hour"),
            billing_cycle_day=data.get("billing_cycle_day", 1) or 1,
            rate_overrides=(
                frozenset(key for key in RATE_FIELDS if key in overrides and key in data)
                if isinstance(overrides, (list, tuple))
                else None
            ),
        )

    def to_dict(self) -> dict:
        """Convert to dictionary."""
        return {
            "plan_type": self.plan_type,
            "peak_rate": self.peak_rate,
            "shoulder_rate": self.shoulder_rate,
            "off_peak_rate": self.off_peak_rate,
            "ev_rate": self.ev_rate,
            "flat_rate": self.flat_rate,
            "peak_start_hour": self.peak_start_hour,
            "peak_end_hour": self.peak_end_hour,
            "billing_cycle_day": self.billing_cycle_day,
            **({CONF_RATE_OVERRIDES: sorted(self.rate_overrides)} if self.rate_overrides is not None else {}),
        }
