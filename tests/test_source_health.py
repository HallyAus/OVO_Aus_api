"""Optional data outages must not masquerade as successful refreshes."""

from unittest.mock import AsyncMock, MagicMock

import pytest

from custom_components.ovo_energy_au.coordinator import OVOEnergyAUDataUpdateCoordinator
from custom_components.ovo_energy_au.diagnostics import async_get_config_entry_diagnostics
from custom_components.ovo_energy_au.sensor import OVOHealthSensor
from custom_components.ovo_energy_au.vehicle import (
    OVOVehicleAuthorizationUnavailable,
    OVOVehicleCommunicationError,
)


@pytest.mark.asyncio
async def test_missing_and_failing_vehicle_sources_recover_without_disclosing_identifiers():
    client = MagicMock()
    car = {"id": "private-vehicle-id"}
    client.get_vehicle_data = AsyncMock(side_effect=[
        [], [car], OVOVehicleAuthorizationUnavailable("private-error"),
        OVOVehicleCommunicationError("private-error"), [], [dict(car, unavailable_sections=["charge_plan"])],
        [dict(car, status="Deauthorised")], [car],
    ])
    client.get_product_agreements = AsyncMock(return_value={
        "productAgreements": [{"product": {"standingChargeCentsPerDay": 0}}]
    })
    client.get_account_extras = AsyncMock(return_value={
        "payments": [], "raf": {"referralCode": "test", "referrals": [], "totalEarned": 0}
    })
    for method in ("get_interval_data", "get_hourly_data", "get_billing_overview",
                   "get_usage_info", "get_statements", "get_contact_info"):
        setattr(client, method, AsyncMock(return_value={}))
    coord = OVOEnergyAUDataUpdateCoordinator(MagicMock(), client, "account")
    coord.last_update_success = True
    health = OVOHealthSensor(coord)
    entry = MagicMock(runtime_data=coord)
    entry.as_dict.return_value = {}
    last = None
    for status, issues in (
        ("none_found", []), ("available", []),
        ("unavailable", ["authorization"]), ("unavailable", ["communication"]),
        ("missing", ["missing_vehicle"]), ("partial", ["charge_plan"]),
        ("partial", ["vendor_authorization"]), ("available", []),
    ):
        coord.data = await coord._async_update_data()
        assert health.native_value == "Hourly Data Unavailable"
        coord.hourly_data_status = "fresh"
        assert health.native_value == ("Partial Data" if issues else "OK")
        attrs = health.extra_state_attributes
        diagnostic = await async_get_config_entry_diagnostics(MagicMock(), entry)
        assert "private-" not in repr((diagnostic, attrs))
        for data in (diagnostic["coordinator"], attrs):
            assert data["vehicle_status"] == status
            assert data["vehicle_issues"] == issues
            assert data["degraded_sources"] == (["vehicles"] if issues else [])
        if status == "available":
            last = attrs["vehicle_last_successful_update"]
            assert last
        else:
            assert attrs["vehicle_last_successful_update"] == last


def test_unavailable_secondary_sources_are_allowlisted():
    coord = MagicMock(hourly_data_status="fresh", data={
        "referral": {"data_status": "stale"},
        "payments_unavailable": True,
        "failed_sources": ["account", "billing", "private-identifier", "supply_charge"],
        "vehicle_issues": ["private-identifier"],
    })
    health = OVOHealthSensor(coord)
    assert health.native_value == "Partial Data"
    assert health.extra_state_attributes["degraded_sources"] == [
        "account", "billing", "payments", "referrals", "supply_charge"
    ]
    assert health.extra_state_attributes["vehicle_issues"] == []
