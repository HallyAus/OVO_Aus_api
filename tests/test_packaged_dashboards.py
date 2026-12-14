"""The release ZIP contains the reviewed templates, separate from runtime code."""

from pathlib import Path

import pytest
import yaml
from jinja2 import Environment, StrictUndefined

ROOT = Path(__file__).resolve().parents[1]
EXAMPLES = ROOT / "custom_components/ovo_energy_au/dashboard_examples"
SOURCE = ROOT / "docs/dashboards"
TEMPLATES = {"dashboard_simple.yaml", "dashboard_hourly.yaml", "dashboard_example.yaml",
             "referrals.yaml", "referrals_package.yaml"}


def test_packaged_examples_match_reviewed_files():
    assert {p.name for p in EXAMPLES.iterdir()} == TEMPLATES
    for name in TEMPLATES:
        assert (EXAMPLES / name).read_text(encoding="utf-8") == (SOURCE / name).read_text(encoding="utf-8")


@pytest.mark.parametrize(("state", "status", "counts", "expected"), [
    ("0", "fresh", {}, "No records"),
    ("unavailable", "unknown", {}, "Waiting for referral data"),
    ("3", "fresh", {"PENDING": 2, "ACTIVE": 1}, "| Pending | 2 |"),
    ("1", "stale", {"OTHER": 1}, "Refresh failed"),
])
def test_referral_summary(state, status, counts, expected):
    config = yaml.safe_load((EXAMPLES / "referrals.yaml").read_text(encoding="utf-8"))
    sections = config["views"][0]["sections"]
    source = next(c["content"] for c in sections[0]["cards"] if c["type"] == "markdown")
    env = Environment(undefined=StrictUndefined)
    attrs = {"data_status": status, "status_counts": counts, "last_successful_update": None}
    text = env.from_string(source).render(
        has_value=lambda _: state != "unavailable", states=lambda _: state,
        state_attr=lambda _, key: attrs[key], as_datetime=lambda value, default: default,
    )
    assert expected in text
    assert ("No records" in text) == (state == "0")
    assert "referral_code" not in source
    assert "daniel16485" not in source
