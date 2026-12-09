"""Deterministic, simulator-neutral reference DC backend for tests and CI.

Not a calibrated power model; intended solely to exercise the federation protocol.
"""

from __future__ import annotations

from dataclasses import replace
from typing import Sequence

from ..contracts import kw_to_watts, watts_to_kw
from ..ports import DcForecast, LocalJob, ScheduleChange


class ToyDatacenterSimulator:
    def __init__(self, idle_kw: float = 100) -> None:
        kw_to_watts(idle_kw)
        self.idle_kw = idle_kw

    def capabilities(self) -> frozenset[str]:
        return frozenset({"observe", "counterfactual"})

    def observe(self, site_id: str, at_s: int, jobs: Sequence[LocalJob]) -> DcForecast:
        demand = watts_to_kw(kw_to_watts(self.idle_kw) + sum(
            kw_to_watts(j.power_kw) for j in jobs if j.start_s <= at_s < j.start_s + j.duration_s
        ))
        return DcForecast(site_id=site_id, at_s=at_s, power_kw=demand, backend="toy")

    def evaluate(
        self, site_id: str, at_s: int, jobs: Sequence[LocalJob], change: ScheduleChange
    ) -> DcForecast:
        known = {j.job_id for j in jobs}
        if not change.new_starts.keys() <= known:
            raise ValueError("proposed schedule contains an unknown job")
        updated = []
        for j in jobs:
            new_start = change.new_starts.get(j.job_id, j.start_s)
            if new_start != j.start_s and (not j.movable or not j.start_s <= new_start <= j.latest_start_s):
                raise ValueError(f"infeasible change for {j.job_id}")
            updated.append(replace(j, start_s=new_start))
        return self.observe(site_id, at_s, updated)
