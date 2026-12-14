"""Check the public dashboards against the integration and synthetic HA states."""

import re
from datetime import datetime
from pathlib import Path
from unittest.mock import MagicMock

import pytest
import yaml
from jinja2 import StrictUndefined
from jinja2.sandbox import ImmutableSandboxedEnvironment

from custom_components.ovo_energy_au import binary_sensor, sensor

DASHBOARDS = Path(__file__).resolve().parents[1] / "docs/dashboards"
NAMES = ("simple", "example", "hourly")
HEALTH = "sensor.ovo_energy_au_integration_health"
TARIFF = "sensor.ovo_energy_au_current_tariff_period"
GRID = "sensor.ovo_energy_au_hourly_graph_data_yesterday_grid_hourly"
SOLAR = GRID.replace("_grid_", "_solar_")


def _source(name):
    return (DASHBOARDS / f"dashboard_{name}.yaml").read_text(encoding="utf-8")


def _cards(name):
    dashboard = yaml.safe_load(_source(name))
    assert dashboard["views"]
    paths = set()
    for view in dashboard["views"]:
        assert view["type"] == "sections" and view["max_columns"] == 2
        assert view["path"] not in paths
        paths.add(view["path"])
        assert view["sections"]
        for section in view["sections"]:
            assert section["type"] == "grid"
            assert section["cards"][0]["type"] == "heading"
            yield from section["cards"]


@pytest.mark.parametrize("name", NAMES)
@pytest.mark.asyncio
async def test_dashboard_uses_native_cards_and_default_entity_names(name):
    """Derive example slugs from the actual default, non-EV sensor factories."""
    entry = MagicMock()
    coordinator = entry.runtime_data
    coordinator.account_id = "sample"
    coordinator.consolidate_devices = False
    coordinator.data = {}
    coordinator.plan_config.plan_type = "free_3"
    known = set()
    for platform, domain in [(sensor, "sensor"), (binary_sensor, "binary_sensor")]:
        entities = []
        await platform.async_setup_entry(MagicMock(), entry, entities.extend)
        for entity in entities:
            friendly = getattr(entity, "name", None) or entity._attr_name
            slug = re.sub("[^a-z0-9]+", "_", f"{entity.device_info['name']} {friendly}".lower()).strip("_")
            if name == "hourly" or getattr(entity, "_attr_entity_registry_enabled_default", True):
                known.add(f"{domain}.{slug}")
    referenced = set(re.findall(r"\b(?:binary_)?sensor\.\w+", _source(name)))
    assert referenced
    assert not referenced - known
    assert "custom:" not in _source(name)
    assert "service:" not in _source(name)
    for card in _cards(name):
        assert card["type"] in {"heading", "markdown", "tile", "entities", "gauge", "history-graph"}
        if card["type"] in {"tile", "gauge"}:
            assert card["entity"] in referenced
        if card["type"] in {"entities", "history-graph"}:
            assert card["entities"] and all(row["entity"] in referenced for row in card["entities"])


def _as_datetime(value, default=None):
    try:
        return datetime.fromisoformat(value)
    except (TypeError, ValueError):
        return default


def _render(name, states, attrs):
    env = ImmutableSandboxedEnvironment(undefined=StrictUndefined)
    env.globals.update(
        has_value=lambda entity: states.get(entity, "unknown") not in {"unknown", "unavailable"},
        states=lambda entity: states.get(entity, "unknown"),
        is_state=lambda entity, value: states.get(entity) == value,
        state_attr=lambda entity, key: attrs.get(entity, {}).get(key),
        as_datetime=_as_datetime,
        as_local=lambda stamp: stamp,
    )
    return "\n".join(
        env.from_string(card["content"]).render().strip()
        for card in _cards(name)
        if card["type"] == "markdown"
    )


@pytest.mark.parametrize("name", NAMES)
def test_dashboard_can_render_before_setup(name):
    result = _render(name, {}, {})
    assert "Waiting for" in result
    assert "None" not in result and "unknown kWh" not in result


def test_tariff_and_partial_updates():
    states = {TARIFF: "Peak", HEALTH: "Partial Data"}
    attrs = {
        TARIFF: {"next_period": "Off-Peak", "next_period_change": "21:00"},
        HEALTH: {"newest_daily_date": "2026-11-10", "degraded_sources": ["vehicles", "supply_charge"]},
    }
    for name in ("simple", "example"):
        result = _render(name, states, attrs)
        assert "21:00" in result and "Off-Peak" in result
        assert "2026-11-10" in result and "vehicles, supply charge" in result
        assert "21:00" not in _render(name, {TARIFF: "unavailable"}, attrs)


def test_daily_and_tariff_tables_handle_zero_and_missing_data():
    days = "sensor.ovo_energy_au_last_3_days_grid_consumption_last_3_days"
    rates = "sensor.ovo_energy_au_rate_breakdown_rate_breakdown_this_month"
    attrs = {
        days: {"days": [{"date": "2026-11-10", "grid_consumption": 0}]},
        rates: {"total_kwh": 13, "total_cost": 5.81, "free_kwh": 0},
    }
    result = _render("example", {days: "0", rates: "13"}, attrs)
    assert "| 2026-11-10 | 0 | N/A |" in result
    assert "| Free | 0 | N/A |" in result
    assert "| **All bands** | **13** | **5.81** |" in result


def test_hourly_matches_by_timestamp_preserving_repeated_hours_and_real_zeros():
    first = "2026-04-05T02:00:00+11:00"
    second = "2026-04-05T02:00:00+10:00"
    states = {GRID: "2", SOLAR: "0.7", HEALTH: "Hourly Data Stale"}
    attrs = {
        GRID: {"hourly_values": [
            {"time": second, "value": 0}, {"time": first, "value": 2},
            {"time": "bad", "value": 42}, {"time": first, "value": None}, {},
        ]},
        SOLAR: {"hourly_values": [{"time": second, "value": 0.7}]},
        HEALTH: {"hourly_data_status": "stale", "hourly_last_successful_update": "bad"},
    }
    result = _render("hourly", states, attrs)
    assert "Stale data" in result and "42 kWh" not in result
    assert result.index("| 02:00 +1100 | 2 | N/A | N/A |") < result.index("| 02:00 +1000 | 0 | 0.7 | N/A |")
    attrs[GRID]["hourly_values"] = [{"time": second, "value": 0}]
    assert "| 02:00 +1000 | 0 | 0.7 | N/A |" in _render("hourly", states, attrs)
    states[GRID] = "unavailable"
    assert "| 02:00 +1000 | N/A | 0.7 | N/A |" in _render("hourly", states, attrs)
