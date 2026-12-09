"""Transport-neutral, explicitly versioned federation domain contracts.

Times are logical seconds from an experiment epoch in virtual-time mode.
Public powers are kW at exact integer-watt resolution; duration is seconds, energy is kWh.
"""

from __future__ import annotations

from dataclasses import dataclass
from enum import StrEnum
from decimal import Decimal, InvalidOperation
from math import isfinite
from typing import Any

SCHEMA_VERSION = 2


def kw_to_watts(kw: float) -> int:
    """Convert public kW to exact integer watts, rejecting sub-watt values."""
    if isinstance(kw, bool) or not isinstance(kw, (int, float)):
        raise ValueError("power must be numeric kW")
    try:
        watts = Decimal(str(kw)) * 1000
        if not watts.is_finite() or watts < 0 or watts != watts.to_integral_value():
            raise ValueError("power must be nonnegative at 1 W resolution")
        return int(watts)
    except InvalidOperation as exc:
        raise ValueError("invalid power") from exc


def watts_to_kw(watts: int) -> float:
    return watts // 1000 if watts % 1000 == 0 else watts / 1000



@dataclass(frozen=True, slots=True)
class FlexRequest:
    request_id: str
    grid_node: str
    reduction_kw: float
    start_s: int
    duration_s: int
    response_deadline_s: int

    def __post_init__(self) -> None:
        kw_to_watts(self.reduction_kw)
        if not self.request_id or not self.grid_node:
            raise ValueError("request_id and grid_node are required")
        if self.reduction_kw <= 0 or self.duration_s <= 0 or self.start_s < 0 or self.response_deadline_s < 0:
            raise ValueError("reduction and duration must be positive")
        if self.response_deadline_s > self.start_s:
            raise ValueError("response deadline must be before activation")

    @property
    def end_s(self) -> int:
        return self.start_s + self.duration_s


@dataclass(frozen=True, slots=True)
class FlexOffer:
    offer_id: str
    request_id: str
    site_id: str
    grid_node: str
    capacity_kw: float
    ramp_s: int
    rebound_kwh: float
    unit_cost: int  # comparable research-policy score, NOT market price
    state_version: int
    expires_s: int

    def __post_init__(self) -> None:
        kw_to_watts(self.capacity_kw)
        if not isfinite(self.rebound_kwh) or self.rebound_kwh < 0:
            raise ValueError("invalid rebound energy")
        if (self.capacity_kw < 0 or self.ramp_s < 0 or self.expires_s < 0
                or self.state_version < 0 or self.unit_cost < 0):
            raise ValueError("invalid offer capacity, ramp, or expiration")


@dataclass(frozen=True, slots=True)
class ReserveCommand:
    reservation_id: str
    request: FlexRequest
    offer: FlexOffer
    desired_kw: float
    expires_s: int

    def __post_init__(self) -> None:
        kw_to_watts(self.desired_kw)


@dataclass(frozen=True, slots=True)
class ReserveAck:
    accepted: bool
    reservation_id: str
    reserved_kw: float = 0
    reason: str = ""

    def __post_init__(self) -> None:
        kw_to_watts(self.reserved_kw)


@dataclass(frozen=True, slots=True)
class SimpleAck:
    accepted: bool
    reason: str = ""


class ReservationState(StrEnum):
    RESERVED = "reserved"
    ARMED = "armed"
    ACTIVATED = "activated"
    RELEASED = "released"
    EXPIRED = "expired"


@dataclass(frozen=True, slots=True)
class WireMessage:
    """A typed envelope. A real transport must authenticate sender independently."""

    kind: str
    sender: str
    receiver: str
    correlation_id: str
    sent_at_s: int
    payload: dict[str, Any]
    schema_version: int = SCHEMA_VERSION

    def __post_init__(self) -> None:
        if self.schema_version != SCHEMA_VERSION:
            raise ValueError(f"unsupported schema version: {self.schema_version}")
        if not self.sender or not self.receiver or not self.correlation_id:
            raise ValueError("sender, receiver and correlation_id are required")
