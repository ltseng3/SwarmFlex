"""RTDS-ready port: real-time samples cannot be stepped by virtual-time consensus.

Emulator is deliberately read-only. It is NOT an RTDS driver or HIL validation.
"""

from __future__ import annotations

from dataclasses import dataclass

from ..ports import CapabilityUnavailable, PowerMeasurement


@dataclass(slots=True)
class EmulatedRTDSGateway:
    grid_node: str
    telemetry: PowerMeasurement | None = None

    def ingest(self, sample: PowerMeasurement) -> None:
        if sample.grid_node != self.grid_node:
            raise ValueError("sample grid node mismatch")
        if self.telemetry and sample.measured_at_s <= self.telemetry.measured_at_s:
            raise ValueError("reordered/duplicate RTDS sample")
        self.telemetry = sample

    def latest(self, grid_node: str, at_s: int) -> PowerMeasurement:
        if grid_node != self.grid_node or self.telemetry is None:
            raise CapabilityUnavailable("no RTDS telemetry")
        return self.telemetry

    def request_setpoint(self, grid_node: str, reduction_kw: int, at_s: int) -> None:
        raise CapabilityUnavailable("RTDS command output disabled in read-only emulator")
