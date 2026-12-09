"""Federated flexibility protocol: request -> offers -> local reservations -> arm.

This is intentionally NOT a global job scheduler or a claimed atomic 2PC system.
Every site remains authoritative; the coordinator only holds public offers/acks.
"""

from __future__ import annotations

from dataclasses import asdict, dataclass

from .clock import Clock
from .contracts import FlexOffer, FlexRequest, ReserveCommand, WireMessage, kw_to_watts, watts_to_kw
from .ports import Transport
from .transport import TransportUnavailable


@dataclass(frozen=True, slots=True)
class Commitment:
    site_id: str
    reservation_id: str
    reserved_kw: float


@dataclass(frozen=True, slots=True)
class NegotiationResult:
    request: FlexRequest
    accepted: bool
    commitments: tuple[Commitment, ...]
    reason: str
    attempts: int

    @property
    def reserved_kw(self) -> float:
        return watts_to_kw(sum(kw_to_watts(c.reserved_kw) for c in self.commitments))


@dataclass(frozen=True, slots=True)
class ActivationResult:
    request_id: str
    confirmed_activation_kw: float
    activated_sites: tuple[str, ...]
    failed_sites: tuple[str, ...]
    unknown_sites: tuple[str, ...] = ()

    @property
    def delivered_kw(self) -> float:
        """Deprecated compatibility alias: acknowledgement, NOT physical delivery."""
        return self.confirmed_activation_kw


class FederationCoordinator:
    """A request-scoped coordinator, hosted by the power-domain agent.

    No cross-DC jobs, no control of private schedulers, no global job storage.
    """

    def __init__(self, transport: Transport, clock: Clock, initiator_id: str = "grid") -> None:
        self.transport = transport
        self.clock = clock
        self.initiator_id = initiator_id
        self._seq = 0
        self._final: dict[str, NegotiationResult] = {}

    def _call(self, site: str, kind: str, request_id: str, payload: dict) -> dict:
        self._seq += 1
        reply = self.transport.request(WireMessage(
            kind=kind, sender=self.initiator_id, receiver=site,
            correlation_id=f"{request_id}:{self._seq}", sent_at_s=self.clock.now_s(),
            payload=payload,
        ))
        if (reply.kind != "flex.reply" or reply.sender != site
                or reply.receiver != self.initiator_id
                or reply.correlation_id != f"{request_id}:{self._seq}"):
            raise ValueError("invalid sender or response type")
        return reply.payload

    def _release_best_effort(self, commitments: list[Commitment], request_id: str) -> None:
        for c in commitments:
            try:
                self._call(c.site_id, "flex.release", request_id, {"reservation_id": c.reservation_id})
            except TransportUnavailable:
                # Site-local lease cleanup is mandatory; remote abort cannot be relied on.
                continue

    def negotiate(
        self, request: FlexRequest, site_ids: tuple[str, ...], max_attempts: int | None = None
    ) -> NegotiationResult:
        cached = self._final.get(request.request_id)
        if cached is not None:
            if cached.request != request:
                raise ValueError("request ID reused with different parameters")
            return cached
        if self.clock.now_s() > request.response_deadline_s:
            return NegotiationResult(request, False, (), "request_deadline_elapsed", 0)
        blocked: set[str] = set()
        bound = max_attempts if max_attempts is not None else len(site_ids) + 1
        for attempt in range(1, bound + 1):
            offers: list[FlexOffer] = []
            for site in sorted(set(site_ids) - blocked):
                try:
                    data = self._call(site, "flex.query", request.request_id, {"request": asdict(request)})
                    offer = FlexOffer(**data["offer"])
                    if (offer.site_id == site and offer.request_id == request.request_id
                            and offer.grid_node == request.grid_node
                            and offer.capacity_kw > 0
                            and offer.expires_s >= self.clock.now_s()):
                        offers.append(offer)
                except (TransportUnavailable, ValueError, KeyError, TypeError):
                    blocked.add(site)
            # A cost heuristic; no unsupported claim of globally optimal power flow.
            offers.sort(key=lambda x: (x.unit_cost, -x.capacity_kw, x.site_id))
            if sum(kw_to_watts(o.capacity_kw) for o in offers) < kw_to_watts(request.reduction_kw):
                return NegotiationResult(request, False, (), "insufficient_feasible_offers", attempt)
            chosen: list[tuple[FlexOffer, float]] = []
            remaining = kw_to_watts(request.reduction_kw)
            for offer in offers:
                if remaining <= 0:
                    break
                desired = min(kw_to_watts(offer.capacity_kw), remaining)
                chosen.append((offer, watts_to_kw(desired)))
                remaining -= desired
            held: list[Commitment] = []
            failed_site: str | None = None
            try:
                for offer, desired in chosen:
                    rid = f"{request.request_id}:attempt-{attempt}:{offer.site_id}"
                    cmd = ReserveCommand(
                        reservation_id=rid, request=request, offer=offer,
                        desired_kw=desired, expires_s=request.response_deadline_s,
                    )
                    data = self._call(
                        offer.site_id, "flex.reserve", request.request_id,
                        {"command": asdict(cmd)},
                    )
                    if (not data["accepted"] or data["reservation_id"] != rid
                            or not kw_to_watts(desired) <= kw_to_watts(data["reserved_kw"]) <= kw_to_watts(offer.capacity_kw)):
                        # If this request took effect but returned an invalid ack,
                        # release the possibly-held ID; otherwise this is a no-op.
                        self._release_best_effort([Commitment(offer.site_id, rid, 0)], request.request_id)
                        failed_site = offer.site_id
                        break
                    held.append(Commitment(offer.site_id, rid, data["reserved_kw"]))
                if failed_site is None:
                    for c in held:
                        data = self._call(c.site_id, "flex.arm", request.request_id,
                                          {"reservation_id": c.reservation_id})
                        if not data["accepted"]:
                            failed_site = c.site_id
                            break
            except (TransportUnavailable, ValueError, KeyError, TypeError):
                failed_site = offer.site_id if len(held) < len(chosen) else c.site_id
            if failed_site is None and sum(kw_to_watts(c.reserved_kw) for c in held) >= kw_to_watts(request.reduction_kw):
                result = NegotiationResult(request, True, tuple(held), "armed", attempt)
                self._final[request.request_id] = result
                return result
            self._release_best_effort(held, request.request_id)
            if failed_site is not None:
                blocked.add(failed_site)
        return NegotiationResult(request, False, (), "negotiation_attempts_exhausted", bound)

    def activate(self, result: NegotiationResult) -> ActivationResult:
        """Explicit simulation-boundary activation; acknowledgement is not delivery.

        Real deployments need a safety policy for late/lost acks and locally autonomous fallback.
        """
        if not result.accepted:
            raise ValueError("cannot activate a rejected plan")
        if self.clock.now_s() != result.request.start_s:
            raise ValueError("activation requires planned time boundary")
        confirmed_watts = 0
        active, failed, unknown = [], [], []
        for c in result.commitments:
            try:
                ack = self._call(c.site_id, "flex.activate", result.request.request_id,
                                 {"reservation_id": c.reservation_id})
                if ack["accepted"]:
                    active.append(c.site_id)
                    confirmed_watts += kw_to_watts(c.reserved_kw)
                else:
                    failed.append(c.site_id)
            except (TransportUnavailable, ValueError, KeyError, TypeError):
                unknown.append(c.site_id)
        return ActivationResult(result.request.request_id, watts_to_kw(confirmed_watts),
                                tuple(active), tuple(failed), tuple(unknown))

    def reconcile_activation(self, result: NegotiationResult) -> ActivationResult:
        """Read durable site status after the delivery boundary, without actuating.

        This reconciles the protocol only; actual electrical reduction must be
        evaluated separately using aligned measurements/counterfactual traces.
        """
        if not result.accepted or self.clock.now_s() < result.request.start_s:
            raise ValueError("reconciliation requires an accepted plan at or after activation time")
        confirmed_watts = 0
        active, failed, unknown = [], [], []
        for c in result.commitments:
            try:
                reply = self._call(c.site_id, "flex.status", result.request.request_id,
                                   {"reservation_id": c.reservation_id})
                if reply["state"] == "activated":
                    if kw_to_watts(reply["reserved_kw"]) != kw_to_watts(c.reserved_kw):
                        raise ValueError("reservation amount mismatch")
                    active.append(c.site_id)
                    confirmed_watts += kw_to_watts(c.reserved_kw)
                elif reply["state"] in {"released", "expired"}:
                    failed.append(c.site_id)
                else:
                    # Missing, armed, or reserved is not evidence of execution.
                    unknown.append(c.site_id)
            except (TransportUnavailable, ValueError, KeyError, TypeError):
                unknown.append(c.site_id)
        return ActivationResult(result.request.request_id, watts_to_kw(confirmed_watts),
                                tuple(active), tuple(failed), tuple(unknown))
