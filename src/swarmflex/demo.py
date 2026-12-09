"""Reproducible federation demo; no external containers or hidden shared job queue."""

from __future__ import annotations

import argparse
import json
from dataclasses import asdict
from pathlib import Path

from .adapters.power import StaticPowerBackend, SupervisorySafetyGate
from .adapters.toy_dc import ToyDatacenterSimulator
from .clock import VirtualClock
from .contracts import FlexRequest
from .federation import FederationCoordinator
from .journal import SiteJournal
from .local import SiteAgent
from .ports import LocalJob
from .transport import InMemoryTransport


def build_lab(clock: VirtualClock, bus: InMemoryTransport, include_backup: bool) -> list[SiteAgent]:
    spec = [
        ("dc-a", 2, [LocalJob("a-1", 600, 600, 450, 1200),
                      LocalJob("a-2", 600, 600, 350, 1200),
                      LocalJob("a-critical", 0, 2000, 900, 0, movable=False)]),
        ("dc-b", 4, [LocalJob("b-1", 600, 600, 500, 1200),
                      LocalJob("b-2", 600, 600, 350, 1200),
                      LocalJob("b-critical", 0, 2000, 850, 0, movable=False)]),
    ]
    if include_backup:
        spec.append(("dc-c", 7, [LocalJob("c-1", 600, 600, 650, 1200),
                                  LocalJob("c-2", 600, 600, 550, 1200),
                                  LocalJob("c-critical", 0, 2000, 800, 0, movable=False)]))
    agents = []
    for site_id, cost, jobs in spec:
        agent = SiteAgent(
            site_id=site_id, grid_node="feeder-east", jobs=jobs,
            twin=ToyDatacenterSimulator(idle_kw=100), clock=clock,
            unit_cost=cost, journal=SiteJournal(),
        )
        bus.register(site_id, agent)
        agents.append(agent)
    return agents


def run_scenario(scenario: str = "normal") -> dict:
    if scenario not in {"normal", "partition", "recover", "activation_loss"}:
        raise ValueError("unsupported scenario")
    clock = VirtualClock(value_s=0)
    bus = InMemoryTransport()
    agents = build_lab(clock, bus, include_backup=scenario == "recover")
    coordinator = FederationCoordinator(bus, clock)
    request = FlexRequest(
        request_id="grid-event-001", grid_node="feeder-east",
        reduction_kw=1150, start_s=600, duration_s=300,
        response_deadline_s=300,
    )
    if scenario in {"partition", "recover"}:
        bus.fail_once.add(("dc-b", "flex.reserve"))
    decision = coordinator.negotiate(request, tuple(a.site_id for a in agents))
    baseline = {
        a.site_id: a.twin.observe(a.site_id, request.start_s, a.private_jobs()).power_kw
        for a in agents
    }
    activation = None
    if decision.accepted:
        grid = StaticPowerBackend()
        SupervisorySafetyGate(max_setpoint_kw=3000).validate(
            grid.latest(request.grid_node, clock.now_s()), decision.reserved_kw, clock.now_s()
        )
        clock.advance_to(request.start_s)
        if scenario == "activation_loss":
            bus.unreachable.add("dc-b")
        activation = coordinator.activate(decision)
    after = {
        a.site_id: a.twin.observe(a.site_id, request.start_s, a.private_jobs()).power_kw
        for a in agents
    }
    actual_delta = sum(baseline.values()) - sum(after.values())
    result = {
        "scenario": scenario,
        "accepted": decision.accepted,
        "request_kw": request.reduction_kw,
        "reserved_kw": decision.reserved_kw,
        "attempts": decision.attempts,
        "reason": decision.reason,
        "commitments": [asdict(c) for c in decision.commitments],
        "activation": asdict(activation) if activation else None,
        "baseline_site_power_kw": baseline,
        "site_power_after_kw": after,
        "actual_reduction_kw": actual_delta,
        "message_counts": dict(sorted(bus.counts.items())),
        "transport_trace": bus.trace,
        "per_site_events": {a.site_id: [name for name, _ in a.journal.events()] for a in agents},
        "backend": "deterministic_toy_dc; OpenDT not running in this demonstration",
    }
    return result


def main() -> None:
    parser = argparse.ArgumentParser(description="Federated, autonomous-DC flexibility simulation")
    parser.add_argument("--scenario", choices=["normal", "partition", "recover", "activation_loss"],
                        default="normal")
    parser.add_argument("--output", type=Path, help="optional JSON experiment output path")
    args = parser.parse_args()
    report = run_scenario(args.scenario)
    data = json.dumps(report, indent=2, sort_keys=True)
    if args.output:
        args.output.parent.mkdir(parents=True, exist_ok=True)
        args.output.write_text(data + "\n", encoding="utf-8")
    print(data)


if __name__ == "__main__":
    main()
