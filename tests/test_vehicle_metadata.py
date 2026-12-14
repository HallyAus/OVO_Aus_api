"""Metadata for read-only vehicle entities must preserve their original keys."""

from types import SimpleNamespace

from homeassistant.components.sensor import SensorDeviceClass, SensorStateClass
from homeassistant.const import UnitOfEnergy
from homeassistant.helpers.entity import EntityCategory

from custom_components.ovo_energy_au.sensors.vehicle import create_vehicle_sensors


def _entities():
    vehicle = {
        "id": "fixture",
        "battery_capacity_kwh": 75.2,
        "preferences": {"optimisation_type": "OVERNIGHT"},
        "charging_times": {"mode": "BASIC"},
    }
    coordinator = SimpleNamespace(account_id="account", data={"vehicles": [vehicle]})
    return {sensor._attr_unique_id: sensor for sensor in create_vehicle_sensors(coordinator, vehicle)}


def test_charging_settings_are_diagnostic_views():
    entities = _entities()
    for key, expected in (("preferences", "OVERNIGHT"), ("schedule", "BASIC")):
        sensor = entities[f"account_vehicle_fixture_{key}"]
        assert sensor._attr_entity_category == EntityCategory.DIAGNOSTIC
        assert sensor.native_value == expected


def test_capacity_is_a_storage_measurement_and_monthly_energy_remains_a_total():
    entities = _entities()
    capacity = entities["account_vehicle_fixture_battery_capacity"]
    assert capacity.native_value == 75.2
    assert capacity._attr_native_unit_of_measurement == UnitOfEnergy.KILO_WATT_HOUR
    assert capacity._attr_device_class == SensorDeviceClass.ENERGY_STORAGE
    assert capacity._attr_state_class == SensorStateClass.MEASUREMENT
    monthly = entities["account_vehicle_fixture_monthly_energy"]
    assert monthly._attr_device_class == SensorDeviceClass.ENERGY
    assert monthly._attr_state_class == SensorStateClass.TOTAL
