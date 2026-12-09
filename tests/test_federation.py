from dataclasses import asdict

import pytest

from swarmflex.clock import VirtualClock
from swarmflex.contracts import FlexRequest, ReserveCommand, WireMessage
from swarmflex.demo import build_lab, run_scenario
from swarmflex.federation import FederationCoordinator
from swarmflex.transport import InMemoryTransport


def test_federated_normal_two_sites_private_workloads():
    report = run_scenario("normal")
    assert report["accepted"]
    assert {x["site_id"] for x in report["commitments"]} == {"dc-a", "dc-b"}
    assert report["actual_reduction_kw"] >= report["request_kw"]
    assert report["actual_reduction_kw"] == report["activation"]["confirmed_activation_kw"]
    assert all("payload" not in entry for entry in report["transport_trace"])


def test_reservation_failure_aborts_without_double_allocation():
    report = run_scenario("partition")
    assert not report["accepted"]
    assert report["actual_reduction_kw"] == 0
    assert "released" in report["per_site_events"]["dc-a"]
    assert "activated" not in report["per_site_events"]["dc-a"]


def test_recovery_retries_idempotent_reservation_ids_are_per_attempt():
    report = run_scenario("recover")
    assert report["accepted"]
    assert report["attempts"] == 2
    assert {c["site_id"] for c in report["commitments"]} == {"dc-a", "dc-c"}
    assert report["actual_reduction_kw"] >= report["request_kw"]
    assert "released" in report["per_site_events"]["dc-a"]


def test_activation_partition_is_reported_not_masked():
    report = run_scenario("activation_loss")
    assert report["accepted"]
    assert report["actual_reduction_kw"] < report["request_kw"]
    assert report["activation"]["unknown_sites"] == ("dc-b",)
    assert report["activation"]["confirmed_activation_kw"] == report["actual_reduction_kw"]


def test_site_rejects_unauthorized_sender_and_wrong_node():
    clock = VirtualClock()
    bus = InMemoryTransport()
    a = build_lab(clock, bus, False)[0]
    req = FlexRequest("r", "feeder-west", 100, 600, 300, 300)
    bad = WireMessage("flex.query", "unknown", "dc-a", "bad", 0, {"request": asdict(req)})
    with pytest.raises(PermissionError):
        bus.request(bad)
    valid = WireMessage("flex.query", "grid", "dc-a", "good", 0, {"request": asdict(req)})
    assert bus.request(valid).payload["offer"]["capacity_kw"] == 0
    assert a.private_jobs()[0].job_id == "a-1"


def test_stale_offer_cannot_claim_same_work_twice():
    clock = VirtualClock()
    bus = InMemoryTransport()
    a = build_lab(clock, bus, False)[0]
    req = FlexRequest("r", "feeder-east", 500, 600, 300, 300)

    def ask(kind, payload, cid):
        return bus.request(WireMessage(kind, "grid", "dc-a", cid, 0, payload)).payload

    offer = ask("flex.query", {"request": asdict(req)}, "q")["offer"]
    from swarmflex.contracts import FlexOffer
    first = ReserveCommand("first", req, FlexOffer(**offer), 450, 300)
    result = ask("flex.reserve", {"command": asdict(first)}, "reserve1")
    assert result["accepted"] and result["reserved_kw"] == 450
    assert ask("flex.reserve", {"command": asdict(first)}, "duplicate") == result
    second = ReserveCommand("second", req, FlexOffer(**offer), 450, 300)
    assert not ask("flex.reserve", {"command": asdict(second)}, "reserve2")["accepted"]
    assert len(a.reservations) == 1


def test_determinism_and_no_global_job_access():
    assert run_scenario("normal") == run_scenario("normal")
    assert not hasattr(FederationCoordinator, "private_jobs")


def test_deadline_does_not_allow_stale_offers():
    clock = VirtualClock(301)
    bus = InMemoryTransport()
    agents = build_lab(clock, bus, False)
    req = FlexRequest("late", "feeder-east", 500, 600, 300, 300)
    res = FederationCoordinator(bus, clock).negotiate(req, tuple(a.site_id for a in agents))
    assert not res.accepted and res.reason == "request_deadline_elapsed"


def test_invalid_clock_and_constraints():
    with pytest.raises(ValueError):
        FlexRequest("r", "n", 100, 600, 300, 601)
    clock = VirtualClock(5)
    with pytest.raises(ValueError):
        clock.advance_to(4)
