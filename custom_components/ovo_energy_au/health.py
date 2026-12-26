"""Aggregate source status shared by diagnostics and Integration Health."""

from __future__ import annotations

from datetime import datetime

from .coordinator import OVOEnergyAUDataUpdateCoordinator

_VEHICLE_ISSUES = {
    "authorization", "communication", "fetch_error", "missing_vehicle",
    "vendor_authorization", "charge_plan", "charging_times", "monthly_energy",
}
_FAILED_SOURCES = {
    "interval", "product_agreements", "supply_charge", "statements", "account", "billing", "usage_info",
}


def source_health(coordinator: OVOEnergyAUDataUpdateCoordinator) -> dict:
    """Expose only counts, timestamps and predefined categories, never provider text."""
    data = coordinator.data or {}
    status = data.get("vehicle_status", "not_checked")
    if status not in {"available", "none_found", "missing", "partial", "unavailable", "not_checked"}:
        status = "unavailable"
    issues = _VEHICLE_ISSUES.intersection(data.get("vehicle_issues") or [])
    failed = _FAILED_SOURCES.intersection(data.get("failed_sources") or [])
    if status in {"missing", "partial", "unavailable"}:
        failed.add("vehicles")
    if data.get("payments_unavailable"):
        failed.add("payments")
    referral = (data.get("referral") or {}).get("data_status", "not_checked")
    if referral not in {"fresh", "unknown", "stale", "not_checked"}:
        referral = "unknown"
    if referral in {"stale", "unknown"}:
        failed.add("referrals")
    last = getattr(coordinator, "vehicle_last_success_time", None)
    return {
        "degraded_sources": sorted(failed),
        "vehicle_status": status,
        "vehicle_issues": sorted(issues),
        "vehicle_last_successful_update": last.isoformat() if isinstance(last, datetime) else None,
        "vehicles_available": len(data.get("vehicles") or []),
        "referral_data_status": referral,
    }
