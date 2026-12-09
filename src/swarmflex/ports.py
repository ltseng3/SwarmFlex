"""Dependency-inversion boundaries. No OpenDT, OpenDC, SwarmAgents or RTDS types here."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Protocol, Sequence, runtime_checkable

from .contracts import WireMessage, kw_to_watts


class CapabilityUnavailable(RuntimeError):
    """A backend intentionally does not claim a control/forecast capability."""


@dataclass(frozen=True, slots=True)
class LocalJob:
    """Private site-local job. Never transmitted over the federation bus."""

    job_id: str
    start_s: int
    duration_s: int
    power_kw: float
    latest_start_s: int
    movable: bool = True
    deadline_s: int | None = None

    def __post_init__(self) -> None:
        kw_to_watts(self.power_kw)
        if any(type(t) is not int for t in (self.start_s, self.duration_s, self.latest_start_s)):
            raise ValueError("job times must be integer seconds")
        if self.deadline_s is not None and type(self.deadline_s) is not int:
            raise ValueError("deadline must be integer seconds")
        if self.deadline_s is None:
            object.__setattr__(self, "deadline_s", self.latest_start_s + self.duration_s)
        if self.deadline_s < self.start_s + self.duration_s:
            raise ValueError("deadline precedes nominal completion")
        if (self.duration_s <= 0 or self.power_kw < 0 or self.start_s < 0
                or self.latest_start_s < self.start_s):
            raise ValueError("invalid job configuration")


@dataclass(frozen=True, slots=True)
class ScheduleChange:
    """A local-only proposal: postponed start times for privately owned jobs."""

    new_starts: dict[str, int]


@dataclass(frozen=True, slots=True)
class DcForecast:
    site_id: str
    at_s: int
    power_kw: float
    backend: str


@runtime_checkable
class DatacenterSimulator(Protocol):
    """Read/predict a local site; no federation or infrastructure assumptions."""

    def capabilities(self) -> frozenset[str]: ...

    def observe(self, site_id: str, at_s: int, jobs: Sequence[LocalJob]) -> DcForecast: ...

    def evaluate(
        self, site_id: str, at_s: int, jobs: Sequence[LocalJob], change: ScheduleChange
    ) -> DcForecast: ...


@runtime_checkable
class WindowFlexibilityResult(Protocol):
    """Simulator-neutral summary of a model-validated interval (kW and kWh)."""
    guaranteed_sampled_kw: float
    rebound_energy_kwh: float
    deadlines_verified: bool


@runtime_checkable
class WindowFlexibilitySimulator(DatacenterSimulator, Protocol):
    """Optional capability: validates all exported samples in a delivery window.

    This is intentionally separate from DatacenterSimulator so old or new DC
    backends that lack interval forecasts can still implement basic observation.
    """
    def evaluate_window(
        self, site_id: str, start_s: int, end_s: int,
        jobs: Sequence[LocalJob], change: ScheduleChange,
    ) -> WindowFlexibilityResult: ...


@runtime_checkable
class Transport(Protocol):
    def request(self, message: WireMessage) -> WireMessage: ...


@runtime_checkable
class MessageHandler(Protocol):
    def receive(self, message: WireMessage) -> WireMessage: ...


@dataclass(frozen=True, slots=True)
class PowerMeasurement:
    grid_node: str
    measured_at_s: int
    voltage_pu: float
    active_power_kw: float
    quality: str
    source: str


@runtime_checkable
class PowerBackend(Protocol):
    def latest(self, grid_node: str, at_s: int) -> PowerMeasurement: ...


@runtime_checkable
class SupervisoryGateway(Protocol):
    def request_setpoint(self, grid_node: str, reduction_kw: int, at_s: int) -> None: ...


@dataclass(frozen=True, slots=True)
class WaterMeasurement:
    """Future water conveyance interface, unit explicit and domain independent."""

    asset_id: str
    measured_at_s: int
    reservoir_level_m: float
    discharge_m3_s: float
    pump_power_kw: float
    quality: str


@runtime_checkable
class WaterBackend(Protocol):
    """Read-only hydraulic state; control will require independent validation."""

    def latest(self, asset_id: str, at_s: int) -> WaterMeasurement: ...
