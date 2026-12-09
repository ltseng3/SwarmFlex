"""Policy correctness without depending on a particular simulator vendor."""
from __future__ import annotations

from dataclasses import dataclass
from types import SimpleNamespace

import pytest

from swarmflex.clock import VirtualClock
from swarmflex.contracts import FlexRequest, ReserveCommand, ReservationState
from swarmflex.federation import FederationCoordinator
from swarmflex.journal import SiteJournal
from swarmflex.local import MeasuredFlexSiteAgent
from swarmflex.ports import CapabilityUnavailable, DcForecast, LocalJob
from swarmflex.transport import InMemoryTransport


@dataclass
class WindowBackend:
    sampled_kw: float = 2.5
    rebound: float = 0.7
    fail: bool = False
    def capabilities(self):
        return frozenset({"observe","counterfactual","window_flexibility"})
    def observe(self, site_id, at_s, jobs):
        return DcForecast(site_id, at_s, 10.0, "dummy")
    def evaluate(self, site_id, at_s, jobs, change):
        return DcForecast(site_id, at_s, 10.0-self.sampled_kw, "dummy")
    def evaluate_window(self, site, start, end, jobs, change):
        if self.fail:
            raise CapabilityUnavailable("simulator offline")
        assert start == 1800 and end == 3600
        assert set(change.new_starts) == {j.job_id for j in jobs if j.movable}
        return SimpleNamespace(guaranteed_sampled_kw=self.sampled_kw,
                               rebound_energy_kwh=self.rebound, deadlines_verified=True)


def make_agent(backend=None, site='a', journal=None, clock=None):
    jobs=[LocalJob('critical',0,7200,0,0,False),
          LocalJob('batch1',1800,3600,0,4200,True),
          LocalJob('batch2',1800,3600,0,4200,True)]
    return MeasuredFlexSiteAgent(site_id=site,grid_node='node',jobs=jobs,
        twin=backend or WindowBackend(),clock=clock or VirtualClock(),
        journal=journal or SiteJournal(),model_margin_kw=0.03)


def request(id='r'):
    return FlexRequest(id,'node',2,1800,1800,1200)


def test_measured_offer_uses_full_window_not_job_kw():
    site=make_agent()
    offer=site._offer(request())
    assert offer.capacity_kw == 2.47
    assert offer.rebound_kwh == 0.7
    assert site.private_jobs()[1].power_kw == 0  # never estimates from private kW hints


def test_measured_offer_fails_closed_when_unavailable():
    agent=make_agent(WindowBackend(fail=True))
    assert agent._offer(request()).capacity_kw == 0


def test_measured_offer_conservative_rounding():
    assert make_agent(WindowBackend(sampled_kw=1.0299))._offer(request()).capacity_kw == 0.999
    assert make_agent(WindowBackend(sampled_kw=1.0301))._offer(request()).capacity_kw == 1


def test_measured_offer_nonfinite_rejected():
    assert make_agent(WindowBackend(sampled_kw=float('nan')))._offer(request()).capacity_kw == 0
    assert make_agent(WindowBackend(rebound=float('inf')))._offer(request()).capacity_kw == 0


def test_measured_reservation_is_versioned_and_idempotent():
    site=make_agent();req=request();offer=site._offer(req)
    cmd=ReserveCommand('lease1',req,offer,1,1200)
    ack=site._reserve(cmd)
    assert ack.accepted and ack.reserved_kw == 2.47
    assert site._reserve(cmd) == ack
    assert site._offer(req).capacity_kw == 0  # held jobs are unavailable
    assert not site._reserve(ReserveCommand('lease2',req,offer,1,1200)).accepted
    assert site._release('lease1').accepted
    assert site._offer(req).capacity_kw == 2.47


def test_measured_site_restart_persists_lease(tmp_path):
    path=tmp_path/'site.sqlite'
    site=make_agent(journal=SiteJournal(path));req=request()
    assert site._reserve(ReserveCommand('l',req,site._offer(req),1,1200)).accepted
    site.journal.close()
    restored=make_agent(journal=SiteJournal(path))
    assert restored._offer(req).capacity_kw == 0
    assert restored._release('l').accepted
    assert restored._offer(req).capacity_kw == 2.47
    restored.journal.close()


def test_measured_federation_two_sites_and_fault():
    tx=InMemoryTransport();clock=VirtualClock();sites={}
    for site in ('a','b'):
        obj=make_agent(WindowBackend(sampled_kw=1.5),site=site,clock=clock)
        tx.register(site,obj);sites[site]=obj
    co=FederationCoordinator(tx,clock)
    req=FlexRequest('normal','node',2,1800,1800,1200)
    result=co.negotiate(req,('a','b'))
    assert result.accepted and result.reserved_kw==2.94
    clock.advance_to(1800)
    assert co.activate(result).confirmed_activation_kw==2.94
    assert all(any(j.start_s==3600 for j in agent.private_jobs() if j.movable)
               for agent in sites.values())
    assert all('job_id' not in str(event) for event in tx.trace)


def test_measured_federation_lost_ack_does_not_claim_success():
    tx=InMemoryTransport();clock=VirtualClock()
    for site in ('a','b'):
        tx.register(site,make_agent(WindowBackend(sampled_kw=1.5),site=site,clock=clock))
    tx.fail_once.add(('b','flex.reserve'))
    co=FederationCoordinator(tx,clock)
    result=co.negotiate(request('lost'),('a','b'))
    assert not result.accepted
    assert tx.counts['flex.release'] >= 1


def test_measured_unsupported_backend_fails_closed():
    class NoWindow:
        def capabilities(self):return frozenset({'observe','counterfactual'})
    agent=make_agent(backend=NoWindow())
    assert agent._offer(request()).capacity_kw==0


def test_reject_invalid_margin():
    with pytest.raises(ValueError):
        MeasuredFlexSiteAgent(site_id='a',grid_node='node',jobs=[],
            twin=WindowBackend(),clock=VirtualClock(),model_margin_kw=-0.01)
