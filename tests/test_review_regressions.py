"""Two research-correctness regression checks for SwarmFlex v0.5.

Run from benchmark/swarmflex-v0.5 in the extracted student archive:
    PYTHONPATH=src python -m pytest -q /path/to/swarmflex_review_regressions.py

Both checks failed on v0.5 and are regression gates for v0.6. No external
simulator, network, Redis, or hardware is required. These tests express desired
behavior for an original-baseline grid commitment and incomplete trace rejection.
"""
from swarmflex.adapters.opendt_bundled import (
    OpenDTBundledAdapter, PowerSample, SimulationTrace,
)
from swarmflex.adapters.toy_dc import ToyDatacenterSimulator
from swarmflex.clock import VirtualClock
from swarmflex.contracts import FlexRequest
from swarmflex.federation import FederationCoordinator
from swarmflex.local import SiteAgent
from swarmflex.ports import CapabilityUnavailable, LocalJob, ScheduleChange
from swarmflex.transport import InMemoryTransport


def test_adjacent_requests_do_not_count_prior_rebound_as_reduction():
    clock = VirtualClock()
    transport = InMemoryTransport()
    jobs = [LocalJob('a', 10, 10, 5, 20), LocalJob('b', 20, 10, 5, 30)]
    twin = ToyDatacenterSimulator(0)
    site = SiteAgent('site', 'node', jobs, twin, clock)
    transport.register('site', site)
    coordinator = FederationCoordinator(transport, clock)
    first = coordinator.negotiate(FlexRequest('r1', 'node', 5, 10, 10, 5), ('site',))
    second = coordinator.negotiate(FlexRequest('r2', 'node', 5, 20, 10, 5), ('site',))
    assert first.accepted
    clock.advance_to(10)
    coordinator.activate(first)
    if not second.accepted:
        return  # A conservative rejection is a valid policy for this fixture.
    clock.advance_to(20)
    outcome = coordinator.activate(second)
    baseline = twin.observe('site', 20, jobs).power_kw
    scheduled = twin.observe('site', 20, site.private_jobs()).power_kw
    assert outcome.confirmed_activation_kw <= baseline - scheduled, (
        f'Confirmed {outcome.confirmed_activation_kw} kW but reduction against the original '
        f'baseline is {baseline-scheduled} kW; prior deferral rebounds here.'
    )


def test_recovery_accounting_does_not_drop_unmatched_candidate_tail():
    baseline = SimulationTrace('site', (
        PowerSample(150, 5, 5/24), PowerSample(300, 0, 0),
    ), '', '', '', 0)
    candidate = SimulationTrace('site', (
        PowerSample(150, 0, 0), PowerSample(300, 0, 0), PowerSample(450, 5, 5/24),
    ), '', '', '', 0)
    adapter = object.__new__(OpenDTBundledAdapter)
    adapter.trace = lambda site, jobs: baseline if jobs[0].start_s == 0 else candidate
    try:
        result = adapter.evaluate_window('site', 0, 150,
            [LocalJob('x', 0, 150, 5, 300)], ScheduleChange({'x': 300}))
    except CapabilityUnavailable:
        return  # Explicitly rejecting an incomplete common horizon is valid.
    assert result.rebound_energy_kwh >= 5/24 - 1e-9, (
        'Candidate-only recovery sample was silently omitted. Either require a '
        'complete common horizon or explicitly model post-baseline load.'
    )
