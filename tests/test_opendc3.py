"""Contract tests, not native OpenDC execution.

FakeCli emits JSON in a file NAMED .parquet; power_reader is explicitly injected.
Live JVM validation is opt-in and must never be inferred from these tests.
"""
from __future__ import annotations

import json
from dataclasses import asdict
from pathlib import Path
from types import SimpleNamespace

import pytest

from swarmflex.adapters.opendc3 import (
    OpenDC3Profile, OpenDC3Simulator, summarize_power, validate_postponement,
)
from swarmflex.ports import CapabilityUnavailable, LocalJob, ScheduleChange


TOPOLOGY = {"clusters": [{"name": "site", "hosts": [{
    "name": "compute", "count": 3,
    "cpu": {"coreCount": 16, "coreSpeed": "2.1 GHz"},
    "memory": {"size": "64 GiB"},
    "cpuPowerModel": {"type": "linear", "idlePower": "100 Watts", "maxPower": "350 Watts"},
}], "powerSource": {"name": "grid", "maxPower": "100000 Watts"}}]}


class FakeCli:
    calls = 0

    def __init__(self, *, fail=False, no_output=False):
        self.fail, self.no_output = fail, no_output
        self.argv = []

    def __call__(self, argv, *, capture_output, text, timeout, check):
        self.calls += 1
        self.argv.append(argv)
        assert argv[1:3] == ["--strict", "run"]
        assert "--no-progress" in argv and "--no-summary" in argv
        if not self.no_output:
            doc = json.loads(Path(argv[3]).read_text())
            assert doc["workloads"][0]["type"] == "inline"
            out_dir = Path(argv[argv.index("-o") + 1])
            leaf = out_dir / doc["name"] / "raw-output" / "0" / "seed=0"
            leaf.mkdir(parents=True, exist_ok=True)
            tasks = doc["workloads"][0]["tasks"]
            target_ms = 900_000
            running = sum(t["cpuCoreCount"] * 100.0 for t in tasks
                if t["submissionTime"] <= target_ms < t["submissionTime"] + t["duration"])
            rows = [{"timestamp": 900_000, "power_source_id": 0,
                     "power_draw": 200.25 + running}]
            (leaf / "powerSource.parquet").write_text(json.dumps(rows))
        return SimpleNamespace(returncode=(7 if self.fail else 0), stdout="mock", stderr="mock failure")


def read_fixture(path: Path):
    return json.loads(path.read_text())


def make(tmp_path, *, site="dc-a", cli=None, topology=None):
    runner = tmp_path / "opendc"
    tmp_path.mkdir(parents=True, exist_ok=True)
    runner.write_text("#!/bin/sh\n")
    runner.chmod(0o755)
    profile = OpenDC3Profile(2, 2100, 4096, 1500)
    cli = cli or FakeCli()
    adapter = OpenDC3Simulator(site_id=site,
            topology=topology or TOPOLOGY, profiles={"private-a": profile, "essential": profile},
            runner_executable=runner, run_root=tmp_path / "runs", process_runner=cli,
            power_reader=read_fixture)
    return adapter, cli


def jobs():
    return (LocalJob("essential", 0, 3600, 0, 0, False),
            LocalJob("private-a", 600, 2400, 50, 1500, True))


def test_real_sdk_json_shape_from_uploaded_source(tmp_path):
    adapter, cli = make(tmp_path)
    digest, experiment = adapter.experiment_for(600, jobs())
    assert len(digest) == 64 and experiment["runs"] == 1
    assert experiment["exportModels"][0]["filesToExport"] == ["powerSource"]
    assert experiment["workloads"][0]["type"] == "inline"
    tasks = experiment["workloads"][0]["tasks"]
    assert [t["submissionTime"] for t in tasks] == [0, 600000]
    assert all(t["duration"] in (2400000, 3600000) for t in tasks)
    assert all("cpuCoreCount" in t and "memory" in t and "fragments" in t for t in tasks)
    assert "timestamp_absolute" not in json.dumps(experiment)
    assert "pathToFile" not in json.dumps(experiment)


def test_candidate_uses_isolated_cli_runs_and_reuses_cache(tmp_path):
    adapter, cli = make(tmp_path)
    old = adapter.observe("dc-a", 600, jobs())
    new = adapter.evaluate("dc-a", 600, jobs(), ScheduleChange({"private-a": 1200}))
    assert old.power_kw > new.power_kw
    assert old.backend == new.backend == "opendc3"
    assert cli.calls == 2
    assert adapter.observe("dc-a", 600, jobs()) == old
    assert cli.calls == 2
    assert len(list((tmp_path / "runs/dc-a").glob("*/result.json"))) == 2
    assert all(list((tmp_path / "runs/dc-a").glob("*/output/*/raw-output/*/seed=*/powerSource.parquet")))


def test_no_double_allocation_of_private_jobs_and_causal_guard(tmp_path):
    adapter, _ = make(tmp_path)
    with pytest.raises(ValueError, match="committed past"):
        adapter.evaluate("dc-a", 700, jobs(), ScheduleChange({"private-a": 1300}))
    with pytest.raises(ValueError, match="unknown job ID"):
        adapter.evaluate("dc-a", 600, jobs(), ScheduleChange({"someone-else": 900}))
    with pytest.raises(ValueError, match="site mismatch"):
        adapter.observe("dc-b", 600, jobs())
    with pytest.raises(ValueError, match="duplicate"):
        adapter.observe("dc-a", 600, [jobs()[0], jobs()[0]])


def test_fail_closed_without_compiled_runner(tmp_path):
    adapter, _ = make(tmp_path)
    adapter.runner_executable.unlink()
    with pytest.raises(CapabilityUnavailable, match="compiled"):
        adapter.observe("dc-a", 600, jobs())
    assert not list((tmp_path / "runs/dc-a").glob("*/result.json"))


def test_fail_closed_when_process_fails_or_parquet_missing(tmp_path):
    adapter, _ = make(tmp_path, cli=FakeCli(fail=True))
    with pytest.raises(CapabilityUnavailable, match="exit 7"):
        adapter.observe("dc-a", 600, jobs())
    adapter2, _ = make(tmp_path / "s2", cli=FakeCli(no_output=True))
    with pytest.raises(CapabilityUnavailable, match="exactly one"):
        adapter2.observe("dc-a", 600, jobs())


def test_precision_sources_reject_duplicates_and_stale():
    rows = [{"timestamp": 900000, "power_source_id": 1, "power_draw": 150.5},
            {"timestamp": 900000, "power_source_id": 2, "power_draw": 350.25}]
    assert summarize_power(rows, 900, 90) == (0.50075, 900000)
    with pytest.raises(CapabilityUnavailable, match="duplicate power"):
        summarize_power(rows + rows[:1], 900, 90)
    with pytest.raises(CapabilityUnavailable, match="stale"):
        summarize_power(rows, 1000, 90)
    with pytest.raises(CapabilityUnavailable, match="invalid OpenDC 3 power sample"):
        summarize_power([{"timestamp": 900000, "power_source_id": 1, "power_draw": float("nan")}], 900, 90)


def test_cache_is_sensitive_to_local_proposed_starts(tmp_path):
    adapter, cli = make(tmp_path)
    a, _ = adapter.experiment_for(600, jobs())
    modified = validate_postponement(jobs(), 600, ScheduleChange({"private-a": 1200}))
    b, _ = adapter.experiment_for(600, modified)
    assert a != b


def test_two_site_separate_histories(tmp_path):
    a, a_cli = make(tmp_path, site="dc-a")
    b, b_cli = make(tmp_path, site="dc-b")
    assert a.observe("dc-a", 600, jobs()).power_kw > 0
    assert b.observe("dc-b", 600, jobs()).power_kw > 0
    assert a_cli.calls == b_cli.calls == 1
    assert (tmp_path / "runs/dc-a").is_dir() and (tmp_path / "runs/dc-b").is_dir()
    assert (tmp_path / "runs/dc-a").resolve() != (tmp_path / "runs/dc-b").resolve()
