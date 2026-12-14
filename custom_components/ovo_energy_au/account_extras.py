"""Validate the account extras independently and expose only referral aggregates."""

from __future__ import annotations

import math
import re
from collections import Counter
from datetime import datetime

# Accept only literal labels. An unknown label may contain arbitrary customer data.
_SAFE_LABELS = frozenset({
    "ACCEPTED", "ACTIVE", "CANCELLED", "CANCELED", "COMPLETE", "COMPLETED",
    "CONFIRMED", "DECLINED", "ELIGIBLE", "EXPIRED", "FAILED", "INACTIVE",
    "INELIGIBLE", "INVITED", "PAID", "PENDING", "REJECTED", "REWARDED",
    "SIGNED_UP", "SUCCESS", "SUCCESSFUL", "SWITCHING", "VALID",
})


def _amount(value: object) -> float | None:
    """Preserve AUD amounts including numeric strings, excluding invalid floats."""
    if isinstance(value, bool) or not isinstance(value, int | float | str):
        return None
    try:
        result = float(value)
    except (ValueError, OverflowError):
        return None
    return result if math.isfinite(result) else None


def referral_snapshot(raf: object, fetched_at: datetime) -> dict | None:
    """A missing list is not evidence of zero referrals."""
    if not isinstance(raf, dict):
        return None
    code = raf.get("referralCode")
    earnings = _amount(raf.get("totalEarned"))
    rows = raf.get("referrals")
    if not isinstance(code, str) or not re.fullmatch(r"[a-zA-Z0-9_-]{1,64}", code):
        return None
    if earnings is None or earnings < 0 or not isinstance(rows, list):
        return None
    counts: Counter[str] = Counter()
    for row in rows:
        status = row.get("status") if isinstance(row, dict) else None
        if not isinstance(status, str) or not status.strip():
            return None
        label = status.strip().upper()
        counts[label if label in _SAFE_LABELS else "OTHER"] += 1
    return {
        "code": code,
        "total_earned": earnings,
        "referral_count": len(rows),
        "status_counts": dict(sorted(counts.items())),
        "last_successful_update": fetched_at.isoformat(),
        "data_status": "fresh",
    }


def payment_rows(raw: object) -> list[dict] | None:
    """Validate payment rows separately from referral data in the same response."""
    if not isinstance(raw, list):
        return None
    payments = []
    for row in raw:
        if not isinstance(row, dict):
            return None
        amount = _amount(row.get("amount"))
        date = row.get("date")
        kind = row.get("type")
        if amount is None or not isinstance(date, str) or not date or not isinstance(kind, str):
            return None
        payments.append({"amount": amount, "date": date, "type": kind})
    return sorted(payments, key=lambda p: p["date"], reverse=True)
