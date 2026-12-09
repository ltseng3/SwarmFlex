"""Deterministic software power backend and explicit supervisory safety gateway."""

from __future__ import annotations

from dataclasses import dataclass

from ..ports import PowerMeasurement


@dataclass(slots=True)
class StaticPowerBackend:
    voltage_pu: float = 1.0
    active_power_kw: float = 2500.0

    def latest(self, grid_node: str, at_s: int) -> PowerMeasurement:
        return PowerMeasurement(grid_node, at_s, self.voltage_pu, self.active_power_kw,
                                quality="simulated", source="static_power_stub")


@dataclass(slots=True)
class SupervisorySafetyGate:
    """A lab-only gate for proposed commands, not a protection relay."""

    min_voltage_pu: float = 0.95
    max_voltage_pu: float = 1.05
    max_telemetry_age_s: int = 5
    max_setpoint_kw: int = 2000

    def validate(self, measurement: PowerMeasurement, reduction_kw: int, at_s: int) -> None:
        if measurement.quality not in {"simulated", "valid"}:
            raise PermissionError("telemetry quality insufficient")
        if measurement.measured_at_s > at_s or at_s - measurement.measured_at_s > self.max_telemetry_age_s:
            raise PermissionError("stale or future-dated telemetry")
        if not self.min_voltage_pu <= measurement.voltage_pu <= self.max_voltage_pu:
            raise PermissionError("voltage outside supervisory envelope")
        if not 0 <= reduction_kw <= self.max_setpoint_kw:
            raise PermissionError("setpoint outside declared limit")
