"""Interface integration tests against upstream OpenDT's verified runner API shape.

The injected runner creates a deterministic JSON fixture *named* .parquet;
these tests check adapter wiring, not actual OpenDC simulation or Parquet IO.
The real backend path is covered by optional smoke tests in scripts/.
"""

from __future__ import annotations

import json
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest

from swarmflex.adapters.opendt_native import ComputeProfile, OpenDTNativeScenarioAdapter
from swarmflex.clock import VirtualClock
from swarmflex.contracts import FlexRequest
from swarmflex.federation import FederationCoordinator
from swarmflex.journal import SiteJournal
from swarmflex.local import SiteAgent
from swarmflex.ports import CapabilityUnavailable, LocalJob, ScheduleChange
from swarmflex.transport import InMemoryTransport


@dataclass
class FakeTask:
    id: int
    submission_time: datetime
    duration: int
    cpu_count: int
    cpu_capacity: float
    mem_capacity: int
    fragments: list


@dataclass
class FakeFragment:
    task_id: int
    duration: int
    cpu_count: int
    cpu_usage: float


class FakeTopology:
    def __init__(self, **params):
        assert "clusters" in params
        self.params = params


class ScenarioRunnerDouble:
    calls = 0
    fail = False

    def __init__(self, opendc_bin_path):
        assert opendc_bin_path.is_file()

    def run_simulation(self, *, tasks, topology, run_dir, run_number, simulated_time,
                       timeout_seconds, scheduler, exports, future):
        ScenarioRunnerDouble.calls += 1
        assert run_number == 1 and exports == ("powerSource",) and future is False
        assert len(tasks) > 0
        assert all(t.duration == t.fragments[0].duration for t in tasks)
        assert all(t.duration > 0 and t.cpu_capacity > 0 for t in tasks)
        if ScenarioRunnerDouble.fail:
            return False, run_dir / "output"
        out = run_dir / "output" / "now"
        out.mkdir(parents=True, exist_ok=True)
        at_s = simulated_time.timestamp()
        active = sum(
            task.cpu_count * 100000
            for task in tasks
            if task.submission_time.timestamp() <= at_s
            < task.submission_time.timestamp() + task.duration / 1000
        )
        rows = [{"timestamp_absolute": int(at_s * 1000),
                 "power_draw": 100000 + active}]
        (out / "powerSource.parquet").write_text(json.dumps(rows))
        return True, run_dir / "output"


def reader(path):
    return json.loads(path.read_text())


@pytest.fixture
def runtime():
    ScenarioRunnerDouble.calls = 0
    ScenarioRunnerDouble.fail = False
    return lambda: (FakeTask, FakeFragment, FakeTopology, ScenarioRunnerDouble)


def adapter(tmp_path, site_id, profiles, runtime):
    topology = tmp_path / f"{site_id}-topology.json"
    topology.write_text(json.dumps({"clusters": [{"name": site_id}]}))
    runner = tmp_path / "fake-OpenDCExperimentRunner"
    runner.touch()
    return OpenDTNativeScenarioAdapter(
        site_id=site_id,
        epoch_utc=datetime(2026, 11, 21, tzinfo=UTC),
        topology_json=topology, runner_executable=runner,
        run_root=tmp_path / "runs", job_profiles=profiles,
        runtime_loader=runtime, power_reader=reader,
    )


def test_native_scenarios_are_isolated_cached_and_causal(tmp_path, runtime):
    twin = adapter(tmp_path, "dc-a", {"private-a": ComputeProfile(2, 2200, 4096, 1100)}, runtime)
    jobs = [LocalJob("private-a", 600, 600, 200, 1200)]
    baseline = twin.observe("dc-a", 600, jobs)
    after = twin.evaluate("dc-a", 600, jobs, ScheduleChange({"private-a": 900}))
    assert (baseline.power_kw, after.power_kw) == (300, 100)
    assert baseline.backend == "opendt_native"
    assert jobs[0].start_s == 600
    assert ScenarioRunnerDouble.calls == 2
    assert twin.observe("dc-a", 600, jobs) == baseline
    assert ScenarioRunnerDouble.calls == 2
    assert len(list((tmp_path / "runs" / "dc-a").glob("*/swarmflex_forecast.json"))) == 2
    with pytest.raises(ValueError, match="committed past"):
        twin.evaluate("dc-a", 900, jobs, ScheduleChange({"private-a": 1200}))
    with pytest.raises(ValueError, match="unknown"):
        twin.evaluate("dc-a", 600, jobs, ScheduleChange({"private-b": 900}))
    with pytest.raises(ValueError, match="wrong site"):
        twin.observe("dc-b", 600, jobs)


def test_native_scenario_no_false_success_when_runner_fails(tmp_path, runtime):
    twin = adapter(tmp_path, "dc-a", {"a": ComputeProfile(1, 1000, 1000, 800)}, runtime)
    ScenarioRunnerDouble.fail = True
    with pytest.raises(CapabilityUnavailable, match="reported scenario failure"):
        twin.observe("dc-a", 600, [LocalJob("a", 600, 600, 100, 1200)])
    assert not list((tmp_path / "runs" / "dc-a").glob("*/swarmflex_forecast.json"))


def test_native_scenario_requires_private_profiles(tmp_path, runtime):
    twin = adapter(tmp_path, "dc-a", {}, runtime)
    with pytest.raises(CapabilityUnavailable, match="missing local compute profiles"):
        twin.observe("dc-a", 600, [LocalJob("a", 600, 600, 100, 1200)])


def test_two_site_federation_works_with_native_adapters(tmp_path, runtime):
    clock = VirtualClock(value_s=0)
    transport = InMemoryTransport()
    a = SiteAgent(
        "dc-a", "feeder-east", [LocalJob("secret-a-1", 600, 600, 200, 1200)],
        adapter(tmp_path, "dc-a", {"secret-a-1": ComputeProfile(2, 2200, 4096, 1100)}, runtime),
        clock, journal=SiteJournal(), unit_cost=2,
    )
    b = SiteAgent(
        "dc-b", "feeder-east", [LocalJob("secret-b-1", 600, 600, 300, 1200)],
        adapter(tmp_path, "dc-b", {"secret-b-1": ComputeProfile(3, 2200, 4096, 1100)}, runtime),
        clock, journal=SiteJournal(), unit_cost=3,
    )
    transport.register("dc-a", a)
    transport.register("dc-b", b)
    coordinator = FederationCoordinator(transport, clock)
    req = FlexRequest("evt-opendt", "feeder-east", 500, 600, 300, 300)
    decision = coordinator.negotiate(req, ("dc-a", "dc-b"))
    assert decision.accepted, decision.reason
    assert decision.reserved_kw == 500
    assert "secret-a-1" not in json.dumps(transport.trace)
    assert "secret-b-1" not in json.dumps(transport.trace)
    before = sum(x.twin.observe(x.site_id, 600, x.private_jobs()).power_kw for x in (a, b))
    clock.advance_to(600)
    activation = coordinator.activate(decision)
    after = sum(x.twin.observe(x.site_id, 600, x.private_jobs()).power_kw for x in (a, b))
    assert activation.confirmed_activation_kw == 500
    assert before - after == 500


def test_native_scenario_detects_changed_topology_hash(tmp_path, runtime):
    twin = adapter(tmp_path, "dc-a", {"a": ComputeProfile(1, 1000, 1000, 800)}, runtime)
    jobs = [LocalJob("a", 600, 600, 100, 1200)]
    twin.observe("dc-a", 600, jobs)
    assert ScenarioRunnerDouble.calls == 1
    with twin.topology_json.open("w") as f:
        json.dump({"clusters": [{"name": "modified"}]}, f)
    twin.observe("dc-a", 600, jobs)
    assert ScenarioRunnerDouble.calls == 2


def test_native_aggregates_independent_power_sources(tmp_path, runtime):
    twin = adapter(tmp_path, "dc-a", {"a": ComputeProfile(1, 1000, 1000, 800)}, runtime)
    ts = int((datetime(2026, 11, 21, tzinfo=UTC) + timedelta(seconds=600)).timestamp() * 1000)
    twin.power_reader = lambda _: [
        {"timestamp_absolute": ts, "power_draw": 125000},
        {"timestamp_absolute": ts, "power_draw": 225000},
    ]
    forecast = twin.observe("dc-a", 600, [LocalJob("a", 600, 600, 100, 1200)])
    assert forecast.power_kw == 350


def test_native_fails_closed_on_invalid_power_prediction(tmp_path, runtime):
    twin = adapter(tmp_path, "dc-a", {"a": ComputeProfile(1, 1000, 1000, 800)}, runtime)
    ts = int((datetime(2026, 11, 21, tzinfo=UTC) + timedelta(seconds=600)).timestamp() * 1000)
    twin.power_reader = lambda _: [{"timestamp_absolute": ts, "power_draw": float("nan")}]
    with pytest.raises(CapabilityUnavailable, match="invalid OpenDC power sample"):
        twin.observe("dc-a", 600, [LocalJob("a", 600, 600, 100, 1200)])


def test_native_retains_subkilowatt_power_precision(tmp_path, runtime):
    twin = adapter(tmp_path, "dc-a", {"private": ComputeProfile(1, 1000, 1000, 800)}, runtime)
    ts = int((datetime(2026, 11, 21, tzinfo=UTC) + timedelta(seconds=600)).timestamp() * 1000)
    twin.power_reader = lambda _: [{"timestamp_absolute": ts, "power_draw": 1234.5}]
    observed = twin.observe("dc-a", 600, [LocalJob("private", 600, 600, 1, 1200)])
    assert observed.power_kw == 1.2345
