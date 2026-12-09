"""Milestone 1: physical schedule isolation, watts, task deadlines and status."""
from dataclasses import asdict
from concurrent.futures import ThreadPoolExecutor
from types import SimpleNamespace

import pytest

from swarmflex.adapters.opendt_bundled import OpenDTBundledAdapter, PowerSample, SimulationTrace
from swarmflex.adapters.toy_dc import ToyDatacenterSimulator
from swarmflex.clock import VirtualClock
from swarmflex.contracts import FlexRequest, WireMessage, kw_to_watts
from swarmflex.federation import FederationCoordinator
from swarmflex.journal import SiteJournal
from swarmflex.local import SiteAgent
from swarmflex.ports import CapabilityUnavailable, LocalJob, ScheduleChange
from swarmflex.transport import InMemoryTransport, TransportUnavailable
from test_measured_federation import WindowBackend, make_agent, request


def laboratory(jobs, journal=None):
    clock = VirtualClock()
    bus = InMemoryTransport()
    site = SiteAgent('a', 'node', jobs, ToyDatacenterSimulator(0), clock, journal=journal)
    bus.register('a', site)
    return clock, site, FederationCoordinator(bus, clock)


def test_future_commitment_protected_from_earlier_rebound():
    _, _, co = laboratory([LocalJob('a', 10, 10, 5, 20), LocalJob('b', 20, 10, 5, 30)])
    assert co.negotiate(FlexRequest('later', 'node', 5, 20, 10, 5), ('a',)).accepted
    assert not co.negotiate(FlexRequest('earlier', 'node', 5, 10, 10, 5), ('a',)).accepted


def test_disjoint_recovery_windows_allow_two_commitments():
    jobs = [LocalJob('a', 10, 10, .1, 20), LocalJob('b', 30, 10, .2, 40)]
    clock, site, co = laboratory(jobs)
    a = co.negotiate(FlexRequest('one', 'node', .1, 10, 10, 5), ('a',))
    b = co.negotiate(FlexRequest('two', 'node', .2, 30, 10, 5), ('a',))
    assert a.accepted and b.accepted
    clock.advance_to(10)
    assert co.activate(a).confirmed_activation_kw == .1
    clock.advance_to(30)
    assert co.activate(b).confirmed_activation_kw == .2
    assert site.private_jobs()[1].start_s == 40


def test_activated_rebound_is_rejected_after_restart(tmp_path):
    jobs = [LocalJob('a', 10, 10, 5, 20), LocalJob('b', 20, 10, 5, 30)]
    path = tmp_path / 'site.db'
    clock, site, co = laboratory(jobs, SiteJournal(path))
    plan = co.negotiate(FlexRequest('first', 'node', 5, 10, 10, 5), ('a',))
    clock.advance_to(10)
    co.activate(plan)
    site.journal.close()
    restored = SiteAgent('a', 'node', [], ToyDatacenterSimulator(0), clock, journal=SiteJournal(path))
    assert restored._offer(FlexRequest('next', 'node', 5, 20, 10, 15)).capacity_kw == 0
    restored.journal.close()


def test_watt_arithmetic_and_subwatt_rejection():
    jobs = [LocalJob('a', 10, 10, .1, 20), LocalJob('b', 10, 10, .2, 20)]
    _, _, co = laboratory(jobs)
    req = FlexRequest('r', 'node', .3, 10, 10, 5)
    assert co.negotiate(req, ('a',)).reserved_kw == .3
    for v in (.0001, float('nan'), float('inf'), True, -1):
        with pytest.raises(ValueError):
            kw_to_watts(v)


def test_fractional_target_three_measured_sites():
    clock = VirtualClock(); bus = InMemoryTransport()
    for name, power in zip('abc', [1.4322216, 1.2637251, 1.1218644]):
        bus.register(name, make_agent(WindowBackend(sampled_kw=power), site=name, clock=clock))
    co = FederationCoordinator(bus, clock)
    plan = co.negotiate(FlexRequest('r', 'node', 3.5, 1800, 1800, 1200), tuple('abc'))
    assert plan.accepted and plan.reserved_kw == 3.726
    clock.advance_to(1800)
    assert co.activate(plan).confirmed_activation_kw == 3.726


def test_explicit_completion_deadline_blocks_nominal_deferral():
    _, site, _ = laboratory([LocalJob('a', 10, 10, 1, 20, deadline_s=25)])
    assert site._offer(FlexRequest('r', 'node', 1, 10, 10, 5)).capacity_kw == 0


def test_missing_window_deadline_certificate_fails_closed():
    class Unverified(WindowBackend):
        def evaluate_window(self, *args):
            return SimpleNamespace(guaranteed_sampled_kw=5, rebound_energy_kwh=1)
    assert make_agent(Unverified())._offer(request()).capacity_kw == 0


HEADER = 'task_id,timestamp,timestamp_absolute,submission_time,finish_time,task_state,num_failures\n'
EPOCH = 1704067200000


def task_adapter():
    adapter = object.__new__(OpenDTBundledAdapter)
    adapter.epoch_ms = EPOCH
    return adapter


def line(task_id=1, timestamp=30000, submission=0, finish=20000, state='COMPLETED', failures=0):
    return f'{task_id},{timestamp},{EPOCH+timestamp},{submission},{finish},{state},{failures}\n'


def test_native_task_deadline_certificate_checks_original_deadline():
    adapter = task_adapter(); jobs = [LocalJob('x', 0, 10, 0, 10)]
    assert adapter._validate_tasks(HEADER + line(), jobs) == 20
    delayed = adapter._schedule(jobs, 0, ScheduleChange({'x': 10}))
    assert delayed[0].deadline_s == jobs[0].deadline_s == 20
    # First submission is 10 seconds into the epoch: native time is relative.
    row = f'1,10000,{EPOCH+20000},0,10000,COMPLETED,0\n'
    assert adapter._validate_tasks(HEADER + row, delayed) == 20


@pytest.mark.parametrize('row', [line(finish=20001), line(finish='', state='RUNNING'),
    line(state='FAILED'), line(failures=1), line(task_id=2), line(submission=1), '',
    line(finish=30001), line(finish=9999), line(timestamp=40000)+line()])
def test_late_failed_missing_or_inconsistent_native_tasks_rejected(row):
    with pytest.raises(CapabilityUnavailable):
        task_adapter()._validate_tasks(HEADER + row, [LocalJob('x', 0, 10, 0, 10)])


def sample(t, kw, energy):
    return PowerSample(t, kw, energy)


def window_adapter(before, after, baseline_finish=450, candidate_finish=450, verified=True):
    adapter = task_adapter()
    def trace(site, jobs):
        original = jobs[0].start_s == 0
        return SimulationTrace(site, tuple(before if original else after), '', '', '', 0,
                               verified, baseline_finish if original else candidate_finish)
    adapter.trace = trace
    return adapter


def test_rebound_uses_energy_counters_and_complete_horizon():
    b = [sample(150, 5, .2), sample(300, 0, 0), sample(450, 0, 0)]
    c = [sample(150, 0, 0), sample(300, 5, .19), sample(450, 5, .01)]
    a = window_adapter(b, c)
    result = a.evaluate_window('a', 0, 150, [LocalJob('x', 0, 150, 5, 150)], ScheduleChange({'x': 150}))
    assert result.guaranteed_sampled_kw == 5
    assert result.shifted_energy_kwh == .2
    assert result.rebound_energy_kwh == pytest.approx(.2)
    assert result.deadlines_verified


@pytest.mark.parametrize('mode', ['tail', 'gap', 'short', 'unverified'])
def test_incomplete_recovery_horizon_fails_closed(mode):
    b = [sample(150, 5, .2), sample(300, 0, 0), sample(450, 0, 0)]
    c = [sample(150, 0, 0), sample(300, 5, .19), sample(450, 5, .01)]
    if mode == 'tail': c += [sample(600, 1, .1)]
    if mode == 'gap': b.pop(1); c.pop(1)
    a = window_adapter(b, c, candidate_finish=600 if mode == 'short' else 450, verified=mode != 'unverified')
    with pytest.raises(CapabilityUnavailable):
        a.evaluate_window('a', 0, 150, [LocalJob('x', 0, 150, 5, 150)], ScheduleChange({'x': 150}))


def test_lost_ack_reconciliation_does_not_actuate_again():
    class LostAck(InMemoryTransport):
        def request(self, message):
            result = super().request(message)
            if message.kind == 'flex.activate':
                raise TransportUnavailable('reply lost after execution')
            return result
    clock = VirtualClock(); bus = LostAck()
    site = SiteAgent('a', 'node', [LocalJob('x', 10, 10, 2, 20)], ToyDatacenterSimulator(0), clock)
    bus.register('a', site); co = FederationCoordinator(bus, clock)
    plan = co.negotiate(FlexRequest('r', 'node', 2, 10, 10, 5), ('a',)); clock.advance_to(10)
    initial = co.activate(plan)
    assert initial.confirmed_activation_kw == 0 and initial.unknown_sites == ('a',)
    assert 'delivered_kw' not in asdict(initial)
    assert site.private_jobs()[0].start_s == 20
    reconciled = co.reconcile_activation(plan)
    assert reconciled.confirmed_activation_kw == 2 and not reconciled.unknown_sites
    assert bus.counts['flex.activate'] == 1


def test_concurrent_reservations_only_one_wins():
    _, site, _ = laboratory([LocalJob('x', 10, 10, 1, 20)])
    req = FlexRequest('r', 'node', 1, 10, 10, 5)
    offer = site._offer(req)
    def reserve(rid):
        command = {'reservation_id': rid, 'request': asdict(req), 'offer': asdict(offer), 'desired_kw': 1, 'expires_s': 5}
        return site.receive(WireMessage('flex.reserve', 'grid', 'a', rid, 0, {'command': command})).payload['accepted']
    with ThreadPoolExecutor(max_workers=2) as pool:
        assert sum(pool.map(reserve, ['one', 'two'])) == 1


def test_actual_archived_opendc_task_lifecycle():
    import csv
    from pathlib import Path
    fixture = Path(__file__).parent / 'fixtures'
    jobs = []
    with (fixture / 'archived_workload.csv').open(newline='') as stream:
        for row in csv.DictReader(stream):
            start = (int(row['submission_ms']) - EPOCH) // 1000
            duration = int(row['duration_ms']) // 1000
            # Original synthetic batch workload has latest start 4200 s;
            # essential service tasks have fixed nominal starts.
            latest = 4200 if duration == 3600 else start
            jobs.append(LocalJob(f'{int(row["id"]):04}', start, duration, 0, latest))
    assert task_adapter()._validate_tasks((fixture / 'archived_task_lifecycle.csv').read_text(), jobs) == 9000
