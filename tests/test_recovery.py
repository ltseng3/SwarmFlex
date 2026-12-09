from dataclasses import asdict

from swarmflex.adapters.toy_dc import ToyDatacenterSimulator
from swarmflex.clock import VirtualClock
from swarmflex.contracts import FlexOffer, FlexRequest, ReserveCommand, WireMessage
from swarmflex.journal import SiteJournal
from swarmflex.local import SiteAgent
from swarmflex.ports import LocalJob


def test_per_site_sqlite_restart_recovers_reservations_and_private_state(tmp_path):
    clock = VirtualClock()
    path = tmp_path / "dc-a.db"
    jobs = [LocalJob("a", 600, 600, 500, 1200)]
    twin = ToyDatacenterSimulator()
    site1 = SiteAgent("dc-a", "node", jobs, twin, clock, journal=SiteJournal(path))

    def request(site, kind, payload):
        return site.receive(WireMessage(kind, "grid", "dc-a", "ref", clock.now_s(), payload)).payload

    req = FlexRequest("event", "node", 400, 600, 300, 300)
    offer = FlexOffer(**request(site1, "flex.query", {"request": asdict(req)})["offer"])
    cmd = ReserveCommand("hold-1", req, offer, 400, 300)
    assert request(site1, "flex.reserve", {"command": asdict(cmd)})["accepted"]
    site1.journal.close()
    site2 = SiteAgent("dc-a", "node", jobs, twin, clock, journal=SiteJournal(path))
    assert len(site2.reservations) == 1
    assert request(site2, "flex.reserve", {"command": asdict(cmd)})["accepted"]
    assert request(site2, "flex.arm", {"reservation_id": "hold-1"})["accepted"]
    clock.advance_to(600)
    assert request(site2, "flex.activate", {"reservation_id": "hold-1"})["accepted"]
    assert site2.private_jobs()[0].start_s == 900
    site2.journal.close()
    site3 = SiteAgent("dc-a", "node", [], twin, clock, journal=SiteJournal(path))
    assert site3.private_jobs()[0].start_s == 900
    assert request(site3, "flex.activate", {"reservation_id": "hold-1"})["accepted"]
    assert site3.private_jobs()[0].start_s == 900  # no repeated shift
    assert sum(event == "activated" for event, _ in site3.journal.events()) == 1
    site3.journal.close()


def test_unarmed_lease_expires_and_releases_work():
    clock = VirtualClock()
    site = SiteAgent("dc-a", "node", [LocalJob("x", 600, 600, 400, 900)],
                     ToyDatacenterSimulator(), clock)
    req = FlexRequest("r", "node", 400, 600, 300, 300)
    def send(kind, data):
        return site.receive(WireMessage(kind, "grid", "dc-a", "k", clock.now_s(), data)).payload
    offer = FlexOffer(**send("flex.query", {"request": asdict(req)})["offer"])
    cmd = ReserveCommand("lease", req, offer, 400, 300)
    assert send("flex.reserve", {"command": asdict(cmd)})["accepted"]
    clock.advance_to(301)
    assert not send("flex.arm", {"reservation_id": "lease"})["accepted"]
    assert site.private_jobs()[0].start_s == 600


def test_armed_but_not_activated_by_start_expires_safely():
    clock = VirtualClock()
    site = SiteAgent("dc-a", "node", [LocalJob("x", 600, 600, 400, 900)],
                     ToyDatacenterSimulator(), clock)
    req = FlexRequest("miss", "node", 400, 600, 300, 300)

    def send(kind, data):
        return site.receive(WireMessage(kind, "grid", "dc-a", "k", clock.now_s(), data)).payload

    offer = FlexOffer(**send("flex.query", {"request": asdict(req)})["offer"])
    cmd = ReserveCommand("missed", req, offer, 400, 300)
    assert send("flex.reserve", {"command": asdict(cmd)})["accepted"]
    assert send("flex.arm", {"reservation_id": "missed"})["accepted"]
    clock.advance_to(601)
    assert not send("flex.activate", {"reservation_id": "missed"})["accepted"]
    assert site.private_jobs()[0].start_s == 600
