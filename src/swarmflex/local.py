"""Autonomous site controller and private workload planner.

Only flexibility envelopes cross the boundary; private jobs remain in this module.
"""

from __future__ import annotations

import hashlib
import json
from dataclasses import asdict, dataclass, replace
from typing import Any
from threading import RLock

from .clock import Clock
from .contracts import (
    FlexOffer,
    FlexRequest,
    ReservationState,
    ReserveAck,
    ReserveCommand,
    SimpleAck,
    WireMessage,
    kw_to_watts, watts_to_kw, SCHEMA_VERSION,
)
from .journal import SiteJournal
from .ports import CapabilityUnavailable, DatacenterSimulator, LocalJob, ScheduleChange, WindowFlexibilitySimulator


@dataclass(slots=True)
class _Reservation:
    reservation_id: str
    request: FlexRequest
    job_ids: tuple[str, ...]
    actual_kw: float
    command_hash: str
    expires_s: int
    state: ReservationState = ReservationState.RESERVED

    def serialize(self) -> dict[str, Any]:
        return {
            "reservation_id": self.reservation_id,
            "request": asdict(self.request),
            "job_ids": list(self.job_ids),
            "actual_kw": self.actual_kw,
            "command_hash": self.command_hash,
            "expires_s": self.expires_s,
            "state": self.state.value,
        }

    @classmethod
    def from_json(cls, data: dict[str, Any]) -> _Reservation:
        return cls(
            reservation_id=data["reservation_id"],
            request=FlexRequest(**data["request"]),
            job_ids=tuple(data["job_ids"]),
            actual_kw=data["actual_kw"],
            command_hash=data["command_hash"],
            expires_s=data["expires_s"],
            state=ReservationState(data["state"]),
        )


class SiteAgent:
    """One site, with its own private jobs, simulator and persistent control state.

    Inbound messages are serialized per agent, including offer revalidation.
    A journal must not be shared by multiple live SiteAgent instances.
    """

    def __init__(
        self,
        site_id: str,
        grid_node: str,
        jobs: list[LocalJob],
        twin: DatacenterSimulator,
        clock: Clock,
        journal: SiteJournal | None = None,
        allowed_requesters: frozenset[str] = frozenset({"grid"}),
        unit_cost: int = 10,
    ) -> None:
        if len({j.job_id for j in jobs}) != len(jobs):
            raise ValueError("duplicate private job IDs")
        self._message_lock = RLock()
        self.site_id = site_id
        self.grid_node = grid_node
        self.clock = clock
        self.twin = twin
        self.journal = journal or SiteJournal()
        self.allowed_requesters = allowed_requesters
        self.unit_cost = unit_cost
        prior = self.journal.snapshot()
        if prior:
            if prior.get("schema_version") != SCHEMA_VERSION:
                raise ValueError("legacy site journal: use a fresh journal for v0.6")
            if prior["site_id"] != site_id or prior["grid_node"] != grid_node:
                raise ValueError("journal belongs to a different site")
            self.jobs = {j["job_id"]: LocalJob(**j) for j in prior["jobs"]}
            self.reservations = {
                r["reservation_id"]: _Reservation.from_json(r)
                for r in prior["reservations"]
            }
            self.version = prior["version"]
        else:
            self.jobs = {j.job_id: j for j in jobs}
            self.reservations: dict[str, _Reservation] = {}
            self.version = 0
            self._save("site_created", {"job_count": len(jobs)})

    def _snapshot(self) -> dict[str, Any]:
        return {
            "schema_version": SCHEMA_VERSION,
            "site_id": self.site_id,
            "grid_node": self.grid_node,
            "jobs": [asdict(j) for j in self.jobs.values()],
            "reservations": [r.serialize() for r in self.reservations.values()],
            "version": self.version,
        }

    def _save(self, event: str, details: dict[str, Any]) -> None:
        try:
            self.journal.record(event, details, self._snapshot())
        except Exception:
            # The journal transaction either committed or rolled back. Reload
            # the durable truth before accepting another message.
            prior = self.journal.snapshot()
            if prior is not None:
                self.jobs = {j["job_id"]: LocalJob(**j) for j in prior["jobs"]}
                self.reservations = {r["reservation_id"]: _Reservation.from_json(r)
                                     for r in prior["reservations"]}
                self.version = prior["version"]
            raise

    def _expire(self) -> None:
        now = self.clock.now_s()
        dirty = False
        for r in self.reservations.values():
            if ((r.state == ReservationState.RESERVED and now > r.expires_s) or
                    (r.state == ReservationState.ARMED and now > r.request.start_s)):
                r.state = ReservationState.EXPIRED
                self.version += 1
                dirty = True
        if dirty:
            self._save("reservation_expiry", {"at_s": now})

    def _held(self) -> set[str]:
        held: set[str] = set()
        for r in self.reservations.values():
            if r.state in {ReservationState.RESERVED, ReservationState.ARMED, ReservationState.ACTIVATED}:
                held.update(r.job_ids)
        return held

    def _eligible(self, request: FlexRequest) -> list[LocalJob]:
        """Only NOT-YET-RUNNING flexible jobs, active for the whole requested window.

        This conservative v0.1 policy intentionally does not promise mid-run pausing.
        """
        held = self._held()
        eligible = sorted(
            (
                j for j in self.jobs.values()
                if j.job_id not in held
                and j.movable
                and j.start_s == request.start_s
                and j.duration_s >= request.duration_s
                and j.latest_start_s >= request.end_s
                and request.end_s + j.duration_s <= j.deadline_s
            ),
            key=lambda j: (-j.power_kw, j.job_id),
        )

        # Isolate commitments across their entire affected interval, not just
        # their delivery windows. For non-additive simulators, conservatively
        # admit at most one committed deferral per site/workload epoch.
        if not eligible:
            return []
        from .adapters.toy_dc import ToyDatacenterSimulator
        proposed_end = request.end_s + max(j.duration_s for j in eligible)
        for r in self.reservations.values():
            if r.state not in {ReservationState.RESERVED, ReservationState.ARMED,
                               ReservationState.ACTIVATED}:
                continue
            if type(self.twin) is not ToyDatacenterSimulator:
                return []
            recovery_end = r.request.end_s + max(self.jobs[j].duration_s for j in r.job_ids)
            if request.start_s < recovery_end and r.request.start_s < proposed_end:
                return []
        return eligible

    def _offer(self, request: FlexRequest) -> FlexOffer:
        self._expire()
        valid = (request.grid_node == self.grid_node
                 and self.clock.now_s() <= request.response_deadline_s
                 and "counterfactual" in self.twin.capabilities())
        capacity = watts_to_kw(sum(kw_to_watts(j.power_kw) for j in self._eligible(request))) if valid else 0
        offer_key = f"{self.site_id}/{request.request_id}/{self.version}"
        offer_id = hashlib.sha256(offer_key.encode()).hexdigest()[:20]
        return FlexOffer(
            offer_id=offer_id,
            request_id=request.request_id,
            site_id=self.site_id,
            grid_node=self.grid_node,
            capacity_kw=capacity,
            ramp_s=0,  # deferral before admission (not preemption)
            rebound_kwh=capacity * request.duration_s / 3600,
            unit_cost=self.unit_cost,
            state_version=self.version,
            expires_s=request.response_deadline_s,
        )

    def _reserve(self, cmd: ReserveCommand) -> ReserveAck:
        self._expire()
        command_hash = hashlib.sha256(json.dumps(asdict(cmd), sort_keys=True).encode()).hexdigest()
        prior = self.reservations.get(cmd.reservation_id)
        if prior:
            if prior.command_hash != command_hash:
                return ReserveAck(False, cmd.reservation_id, reason="reservation_id_conflict")
            return ReserveAck(
                accepted=prior.state in {ReservationState.RESERVED, ReservationState.ARMED, ReservationState.ACTIVATED},
                reservation_id=cmd.reservation_id,
                reserved_kw=prior.actual_kw,
                reason="" if prior.state == ReservationState.RESERVED else prior.state.value,
            )
        request = cmd.request
        offer = self._offer(request)
        if (offer != cmd.offer or
                cmd.expires_s > request.start_s or
                cmd.expires_s > request.response_deadline_s or
                self.clock.now_s() > cmd.expires_s or
                cmd.desired_kw <= 0 or cmd.desired_kw > offer.capacity_kw):
            return ReserveAck(False, cmd.reservation_id, reason="stale_or_infeasible_offer")
        chosen: list[LocalJob] = []
        for job in self._eligible(request):
            chosen.append(job)
            if sum(kw_to_watts(j.power_kw) for j in chosen) >= kw_to_watts(cmd.desired_kw):
                break
        actual = watts_to_kw(sum(kw_to_watts(j.power_kw) for j in chosen))
        if actual < cmd.desired_kw:
            return ReserveAck(False, cmd.reservation_id, reason="insufficient_local_capacity")
        # Validate effects using backend; a read-only backend must refuse rather than bluff.
        change = ScheduleChange({j.job_id: request.end_s for j in chosen})
        try:
            baseline = self.twin.observe(self.site_id, request.start_s, tuple(self.jobs.values()))
            projected = self.twin.evaluate(self.site_id, request.start_s, tuple(self.jobs.values()), change)
        except CapabilityUnavailable:
            return ReserveAck(False, cmd.reservation_id, reason="twin_counterfactual_unavailable")
        if baseline.power_kw - projected.power_kw + 1e-9 < actual:
            return ReserveAck(False, cmd.reservation_id, reason="twin_rejected_reduction")
        self.reservations[cmd.reservation_id] = _Reservation(
            reservation_id=cmd.reservation_id,
            request=request,
            job_ids=tuple(j.job_id for j in chosen),
            actual_kw=actual,
            command_hash=command_hash,
            expires_s=cmd.expires_s,
        )
        self.version += 1
        self._save("reserved", {"reservation_id": cmd.reservation_id, "kw": actual})
        return ReserveAck(True, cmd.reservation_id, actual)

    def _arm(self, reservation_id: str) -> SimpleAck:
        self._expire()
        r = self.reservations.get(reservation_id)
        if r is None:
            return SimpleAck(False, "reservation_missing")
        if r.state in {ReservationState.ARMED, ReservationState.ACTIVATED}:
            return SimpleAck(True, "idempotent")
        if r.state != ReservationState.RESERVED:
            return SimpleAck(False, "not_reserved")
        if self.clock.now_s() > r.expires_s:
            return SimpleAck(False, "expired")
        r.state = ReservationState.ARMED
        self._save("armed", {"reservation_id": reservation_id})
        return SimpleAck(True)

    def _activate(self, reservation_id: str) -> SimpleAck:
        self._expire()
        r = self.reservations.get(reservation_id)
        if r is None:
            return SimpleAck(False, "reservation_missing")
        if r.state == ReservationState.ACTIVATED:
            return SimpleAck(True, "idempotent")
        if r.state != ReservationState.ARMED:
            return SimpleAck(False, "not_armed")
        if self.clock.now_s() != r.request.start_s:
            return SimpleAck(False, "activation_requires_exact_simulation_boundary")
        for job_id in r.job_ids:
            j = self.jobs[job_id]
            self.jobs[job_id] = replace(j, start_s=r.request.end_s)
        r.state = ReservationState.ACTIVATED
        self.version += 1
        self._save("activated", {"reservation_id": reservation_id, "kw": r.actual_kw})
        return SimpleAck(True)

    def _release(self, reservation_id: str) -> SimpleAck:
        r = self.reservations.get(reservation_id)
        if r is None:
            return SimpleAck(True, "not_found")
        if r.state == ReservationState.ACTIVATED:
            return SimpleAck(False, "already_executed")
        if r.state in {ReservationState.RELEASED, ReservationState.EXPIRED}:
            return SimpleAck(True, "idempotent")
        r.state = ReservationState.RELEASED
        self.version += 1
        self._save("released", {"reservation_id": reservation_id})
        return SimpleAck(True)

    def receive(self, message: WireMessage) -> WireMessage:
        with self._message_lock:
            return self._receive_locked(message)

    def _receive_locked(self, message: WireMessage) -> WireMessage:
        if message.receiver != self.site_id or message.sender not in self.allowed_requesters:
            raise PermissionError("unauthorized federation request")
        if message.kind == "flex.query":
            request = FlexRequest(**message.payload["request"])
            result: Any = {"offer": asdict(self._offer(request))}
        elif message.kind == "flex.reserve":
            cmd_dict = message.payload["command"]
            cmd = ReserveCommand(
                reservation_id=cmd_dict["reservation_id"],
                request=FlexRequest(**cmd_dict["request"]),
                offer=FlexOffer(**cmd_dict["offer"]),
                desired_kw=cmd_dict["desired_kw"],
                expires_s=cmd_dict["expires_s"],
            )
            result = asdict(self._reserve(cmd))
        elif message.kind == "flex.status":
            self._expire()
            r = self.reservations.get(str(message.payload["reservation_id"]))
            result = {"state": r.state.value if r is not None else "missing",
                      "reserved_kw": r.actual_kw if r is not None else 0}
        elif message.kind in {"flex.arm", "flex.activate", "flex.release"}:
            rid = str(message.payload["reservation_id"])
            method = {
                "flex.arm": self._arm,
                "flex.activate": self._activate,
                "flex.release": self._release,
            }[message.kind]
            result = asdict(method(rid))
        else:
            raise ValueError(f"unsupported message type {message.kind}")
        return WireMessage(
            kind="flex.reply", sender=self.site_id, receiver=message.sender,
            correlation_id=message.correlation_id, sent_at_s=self.clock.now_s(), payload=result,
        )

    def private_jobs(self) -> tuple[LocalJob, ...]:
        """Internal/debug-only inspection. Never used by the federation coordinator."""
        with self._message_lock:
            return tuple(self.jobs.values())


class MeasuredFlexSiteAgent(SiteAgent):
    """A site that bids only simulator-verified window-level IT-power reductions.

    Works with any local simulator implementing `evaluate_window`; there are no
    OpenDT imports. In this initial admission-deferral policy, the site reserves
    its entire eligible batch set; it does not promise a continuously divisible
    power response, nor claim to actuate running jobs.
    """

    def __init__(self, *args, model_margin_kw: float = 0.03, **kwargs):
        from math import isfinite
        if not isfinite(model_margin_kw) or model_margin_kw < 0:
            raise ValueError("model margin must be nonnegative")
        super().__init__(*args, **kwargs)
        self.model_margin_kw = model_margin_kw

    def _measured_window(self, request: FlexRequest):
        eligible = self._eligible(request)
        if not eligible:
            return None
        if not isinstance(self.twin, WindowFlexibilitySimulator):
            raise CapabilityUnavailable("backend lacks validated window forecasts")
        change = ScheduleChange({j.job_id: request.end_s for j in eligible})
        return self.twin.evaluate_window(self.site_id, request.start_s, request.end_s,
                                         tuple(self.jobs.values()), change)

    def _offer(self, request: FlexRequest) -> FlexOffer:
        self._expire()
        valid = (request.grid_node == self.grid_node
                 and self.clock.now_s() <= request.response_deadline_s)
        capacity = 0
        rebound = 0.0
        if valid:
            try:
                window = self._measured_window(request)
                if window is not None:
                    from math import isfinite
                    kw = window.guaranteed_sampled_kw
                    if not isfinite(kw) or kw < 0:
                        raise CapabilityUnavailable("invalid window capacity")
                    if not getattr(window, "deadlines_verified", False):
                        raise CapabilityUnavailable("simulator did not verify task deadlines")
                    from decimal import Decimal, ROUND_FLOOR
                    watts = int(((Decimal(str(kw)) - Decimal(str(self.model_margin_kw))) * 1000).to_integral_value(rounding=ROUND_FLOOR))
                    capacity = watts_to_kw(max(0, watts))
                    rebound = round(float(window.rebound_energy_kwh), 6)
                    if not isfinite(rebound) or rebound < 0:
                        raise CapabilityUnavailable("invalid rebound energy")
            except (CapabilityUnavailable, ValueError):
                # A missing/unusable simulator MUST fail closed, not offer a made-up value.
                capacity, rebound = 0, 0.0
        offer_key = f"{self.site_id}/{request.request_id}/{self.version}"
        offer_id = hashlib.sha256(offer_key.encode()).hexdigest()[:20]
        return FlexOffer(
            offer_id=offer_id, request_id=request.request_id,
            site_id=self.site_id, grid_node=self.grid_node,
            capacity_kw=capacity, ramp_s=0,
            rebound_kwh=rebound, unit_cost=self.unit_cost,
            state_version=self.version, expires_s=request.response_deadline_s,
        )

    def _reserve(self, cmd: ReserveCommand) -> ReserveAck:
        self._expire()
        command_hash = hashlib.sha256(json.dumps(asdict(cmd), sort_keys=True).encode()).hexdigest()
        prior = self.reservations.get(cmd.reservation_id)
        if prior is not None:
            if prior.command_hash != command_hash:
                return ReserveAck(False, cmd.reservation_id, reason="reservation_id_conflict")
            return ReserveAck(
                prior.state in {ReservationState.RESERVED, ReservationState.ARMED, ReservationState.ACTIVATED},
                cmd.reservation_id, prior.actual_kw,
                "" if prior.state == ReservationState.RESERVED else prior.state.value,
            )
        request = cmd.request
        offer = self._offer(request)
        if (offer != cmd.offer or cmd.expires_s > request.start_s
            or cmd.expires_s > request.response_deadline_s
            or self.clock.now_s() > cmd.expires_s
            or cmd.desired_kw <= 0 or cmd.desired_kw > offer.capacity_kw):
            return ReserveAck(False, cmd.reservation_id, reason="stale_or_infeasible_offer")
        chosen = self._eligible(request)
        if not chosen:
            return ReserveAck(False, cmd.reservation_id, reason="no_eligible_jobs")
        # Atomic at the local site: claim all jobs underlying this indivisible offer.
        # Reserved kW is limited to the validated conservative advertised capacity.
        actual = offer.capacity_kw
        self.reservations[cmd.reservation_id] = _Reservation(
            reservation_id=cmd.reservation_id, request=request,
            job_ids=tuple(j.job_id for j in chosen), actual_kw=actual,
            command_hash=command_hash, expires_s=cmd.expires_s,
        )
        self.version += 1
        self._save("reserved_model_verified", {"reservation_id":cmd.reservation_id,"kw":actual})
        return ReserveAck(True, cmd.reservation_id, actual)
