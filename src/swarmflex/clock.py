"""Explicit virtual and wall time modes; not a hard-real-time scheduler."""

from __future__ import annotations

import time
from dataclasses import dataclass
from typing import Protocol


class Clock(Protocol):
    def now_s(self) -> int: ...


@dataclass(slots=True)
class VirtualClock:
    value_s: int = 0

    def now_s(self) -> int:
        return self.value_s

    def advance_to(self, value_s: int) -> None:
        if value_s < self.value_s:
            raise ValueError("virtual time cannot go backwards")
        self.value_s = value_s


class WallClock:
    def now_s(self) -> int:
        return int(time.time())
