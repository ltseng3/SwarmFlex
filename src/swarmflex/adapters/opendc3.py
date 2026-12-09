"""OpenDC 3 CLI backend for the simulator-neutral DatacenterSimulator port.

Integration is based on the OpenDC 3 source supplied by the user. This is NOT
OpenDT's bundled OpenDC 2 --experiment-path runner. It uses the SDK JSON schema
and `opendc --strict run ... -o ...`, and reads per-run powerSource.parquet.

The adapter owns one site's PRIVATE workload. It can predict counterfactual
*admission/postponement* only; it neither preempts real workloads nor executes
inter-site transfers. Every result has a separate on-disk experiment and audit.
"""
from __future__ import annotations

import hashlib
import json
import math
import os
import re
import subprocess
import threading
from dataclasses import asdict, dataclass, replace
from pathlib import Path
from typing import Any, Callable, Mapping, Sequence

from ..ports import CapabilityUnavailable, DatacenterSimulator, DcForecast, LocalJob, ScheduleChange


@dataclass(frozen=True, slots=True)
class OpenDC3Profile:
    cpu_count: int
    cpu_capacity_mhz: float
    memory_mib: int
    cpu_usage_mhz: float

    def __post_init__(self) -> None:
        if (not 0 < self.cpu_count <= 32767 or self.memory_mib < 0 or
            not math.isfinite(self.cpu_capacity_mhz) or
            not math.isfinite(self.cpu_usage_mhz) or
            not 0 <= self.cpu_usage_mhz <= self.cpu_capacity_mhz or
            self.cpu_capacity_mhz <= 0):
            raise ValueError("invalid OpenDC 3 compute profile")


def read_parquet_power(path: Path) -> list[dict[str, Any]]:
    """Read real OpenDC 3 power samples, not the older timestamp_absolute schema."""
    try:
        import pandas as pd
        return pd.read_parquet(
            path, columns=["timestamp", "power_source_id", "power_draw"]
        ).to_dict("records")
    except ImportError as exc:
        raise CapabilityUnavailable("OpenDC 3 power analysis needs pandas + pyarrow") from exc


def validate_postponement(jobs: Sequence[LocalJob], at_s: int,
                          change: ScheduleChange) -> tuple[LocalJob, ...]:
    if at_s < 0:
        raise ValueError("negative decision time")
    ids = {j.job_id for j in jobs}
    if len(ids) != len(jobs):
        raise ValueError("duplicate local job IDs")
    if not change.new_starts.keys() <= ids:
        raise ValueError("unknown job ID in local schedule proposal")
    result = []
    for job in jobs:
        new = change.new_starts.get(job.job_id, job.start_s)
        if new != job.start_s:
            if not job.movable or job.start_s < at_s or not job.start_s <= new <= job.latest_start_s:
                raise ValueError("would change committed past or ineligible local workload")
        result.append(replace(job, start_s=new))
    return tuple(result)


def _task(job: LocalJob, profile: OpenDC3Profile, numeric_id: int) -> dict[str, Any]:
    """SDK TaskSpec: time in ms and CPU in MHz; memory in MiB (explicit units)."""
    return {
        "id": numeric_id,
        "submissionTime": job.start_s * 1000,
        "duration": job.duration_s * 1000,
        "cpuCoreCount": profile.cpu_count,
        "cpuCapacity": profile.cpu_capacity_mhz,
        "memory": profile.memory_mib,
        "deferrable": job.movable,
        "fragments": [{"duration": job.duration_s * 1000,
                       "cpuUsage": profile.cpu_usage_mhz}],
    }


def _experiment(site_id: str, name: str, topology: Mapping[str, Any],
                jobs: Sequence[LocalJob], profiles: Mapping[str, OpenDC3Profile],
                scheduler: str, export_interval_s: int) -> dict[str, Any]:
    """Inline SDK ExperimentSpec matching uploaded OpenDC 3 tiny-experiment.json."""
    if not jobs or min(j.start_s for j in jobs) != 0:
        raise CapabilityUnavailable(
            "OpenDC 3 experiment requires an anchor workload at t=0 for relative sampling"
        )
    if not isinstance(topology.get("clusters"), list) or not topology["clusters"]:
        raise ValueError("OpenDC 3 SDK topology requires clusters")
    tasks = [_task(j, profiles[j.job_id], i) for i, j in
             enumerate(sorted(jobs, key=lambda j: j.job_id))]
    return {
        "name": name,
        "topologies": [json.loads(json.dumps(dict(topology)))],
        "workloads": [{"type": "inline", "tasks": tasks}],
        "allocationPolicies": [{"type": "prefab", "scheduler": scheduler}],
        "exportModels": [{"exportInterval": export_interval_s * 1000,
                          "printFrequency": None,
                          "filesToExport": ["powerSource"]}],
        "runs": 1,
        "initialSeed": 0,
    }


def summarize_power(rows: list[dict[str, Any]], target_s: int,
                    freshness_s: int) -> tuple[float, int]:
    """Aggregate distinct source IDs at the latest complete sample <= target."""
    by_time: dict[int, dict[int, float]] = {}
    for row in rows:
        try:
            ts = int(row["timestamp"])
            source = int(row["power_source_id"])
            power = float(row["power_draw"])
        except (KeyError, TypeError, ValueError, OverflowError) as exc:
            raise CapabilityUnavailable("invalid OpenDC 3 powerSource columns") from exc
        if not math.isfinite(power) or power < 0 or ts < 0:
            raise CapabilityUnavailable("invalid OpenDC 3 power sample")
        sources = by_time.setdefault(ts, {})
        if source in sources:
            raise CapabilityUnavailable("duplicate power source at same timestamp")
        sources[source] = power
    target_ms = target_s * 1000
    eligible = [ts for ts in by_time if ts <= target_ms]
    if not eligible:
        raise CapabilityUnavailable("no OpenDC 3 sample before forecast boundary")
    last = max(eligible)
    if target_ms - last > freshness_s * 1000:
        raise CapabilityUnavailable("OpenDC 3 power data too stale")
    return round(sum(by_time[last].values()) / 1000, 6), last


class OpenDC3Simulator(DatacenterSimulator):
    """Replaceable, isolated site-specific OpenDC 3 scenario evaluator.

    The CLI and Parquet reader are injectable in contract tests. This allows
    dependency-free wiring tests without falsely claiming the native JVM ran.
    """
    def __init__(self, *, site_id: str, topology: Mapping[str, Any],
                 profiles: Mapping[str, OpenDC3Profile], runner_executable: Path,
                 run_root: Path, scheduler: str = "Mem", export_interval_s: int = 60,
                 forecast_offset_s: int = 300, freshness_s: int = 90,
                 timeout_s: int = 240, simulator_revision: str = "opendc3-uploaded-source",
                 process_runner: Callable[..., Any] = subprocess.run,
                 power_reader: Callable[[Path], list[dict[str, Any]]] = read_parquet_power) -> None:
        if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,79}", site_id):
            raise ValueError("invalid site identifier")
        if (export_interval_s <= 0 or forecast_offset_s < 0 or
                freshness_s < 0 or timeout_s <= 0):
            raise ValueError("invalid simulation timing configuration")
        if scheduler not in {"Mem", "CoreMem", "ActiveServers", "ActiveServersInv", "ProvisionedCores", "Random"}:
            raise ValueError("unsupported OpenDC scheduler")
        self.site_id = site_id
        self.topology = json.loads(json.dumps(dict(topology)))
        self.profiles = dict(profiles)
        self.runner_executable = Path(runner_executable)
        self.run_root = Path(run_root)
        self.scheduler = scheduler
        self.export_interval_s = export_interval_s
        self.forecast_offset_s = forecast_offset_s
        self.freshness_s = freshness_s
        self.timeout_s = timeout_s
        self.simulator_revision = simulator_revision
        self.process_runner = process_runner
        self.power_reader = power_reader
        self._lock = threading.RLock()

    def capabilities(self) -> frozenset[str]:
        return frozenset({"observe", "counterfactual"})

    def observe(self, site_id: str, at_s: int, jobs: Sequence[LocalJob]) -> DcForecast:
        return self._run(site_id, at_s, tuple(jobs))

    def evaluate(self, site_id: str, at_s: int, jobs: Sequence[LocalJob],
                 change: ScheduleChange) -> DcForecast:
        return self._run(site_id, at_s, validate_postponement(jobs, at_s, change))

    def experiment_for(self, at_s: int, jobs: Sequence[LocalJob]) -> tuple[str, dict[str, Any]]:
        if at_s < 0 or len(set(j.job_id for j in jobs)) != len(jobs):
            raise ValueError("negative decision time or duplicate job IDs")
        missing = set(j.job_id for j in jobs) - self.profiles.keys()
        if missing:
            raise CapabilityUnavailable("missing private compute profile for " + ", ".join(sorted(missing)))
        key = {
            "site_id": self.site_id,
            "at_s": at_s,
            "jobs": [asdict(j) for j in sorted(jobs, key=lambda j: j.job_id)],
            "profiles": {k: asdict(v) for k, v in sorted(self.profiles.items())},
            "topology": self.topology,
            "scheduler": self.scheduler,
            "export_interval_s": self.export_interval_s,
            "forecast_offset_s": self.forecast_offset_s,
            "freshness_s": self.freshness_s,
            "runner_path": str(self.runner_executable),
            "revision": self.simulator_revision,
        }
        digest = hashlib.sha256(json.dumps(key, sort_keys=True).encode()).hexdigest()
        return digest, _experiment(self.site_id, f"sf_{self.site_id}_{digest[:12]}",
                                   self.topology, jobs, self.profiles,
                                   self.scheduler, self.export_interval_s)

    def _run(self, site_id: str, at_s: int, jobs: tuple[LocalJob, ...]) -> DcForecast:
        if site_id != self.site_id:
            raise ValueError("site mismatch")
        digest, experiment = self.experiment_for(at_s, jobs)
        folder = self.run_root / site_id / digest
        result_path = folder / "result.json"
        with self._lock:
            if result_path.exists():
                result = json.loads(result_path.read_text())
                expected = folder / result["relative_power_path"]
                if expected.is_file() and hashlib.sha256(expected.read_bytes()).hexdigest() == result["power_sha256"]:
                    return DcForecast(site_id, at_s, float(result["power_kw"]), "opendc3")
            if not (self.runner_executable.is_file() and os.access(self.runner_executable, os.X_OK)):
                raise CapabilityUnavailable("OpenDC 3 compiled 'opendc' executable unavailable")
            folder.mkdir(parents=True, exist_ok=True)
            experiment_path = folder / "experiment.json"
            experiment_path.write_text(json.dumps(experiment, indent=2) + "\n", encoding="utf-8")
            out_dir = folder / "output"
            argv = [str(self.runner_executable), "--strict", "run", str(experiment_path),
                    "-o", str(out_dir), "--no-progress", "--no-summary"]
            try:
                completed = self.process_runner(argv, capture_output=True, text=True,
                                                timeout=self.timeout_s, check=False)
            except (OSError, subprocess.TimeoutExpired) as exc:
                raise CapabilityUnavailable("OpenDC 3 subprocess could not complete") from exc
            (folder / "stdout.log").write_text((completed.stdout or "")[-80000:])
            (folder / "stderr.log").write_text((completed.stderr or "")[-80000:])
            if completed.returncode != 0:
                raise CapabilityUnavailable(f"OpenDC 3 failed (exit {completed.returncode}); inspect stderr.log")
            candidates = list(out_dir.glob("*/raw-output/*/seed=*/powerSource.parquet"))
            if len(candidates) != 1:
                raise CapabilityUnavailable(f"expected exactly one OpenDC 3 powerSource output; found {len(candidates)}")
            power_file = candidates[0]
            kw, sampled_at = summarize_power(self.power_reader(power_file),
                                             at_s + self.forecast_offset_s, self.freshness_s)
            result = {
                "status": "OPENDC3_OUTPUT_PARSED",
                "power_kw": kw, "sample_time_ms": sampled_at,
                "relative_power_path": str(power_file.relative_to(folder)),
                "power_sha256": hashlib.sha256(power_file.read_bytes()).hexdigest(),
                "input_sha256": digest,
                "revision": self.simulator_revision,
                "source": "OpenDC3 CLI SDK schema; source upload only unless CLI really executed",
            }
            temp = folder / "result.json.tmp"
            temp.write_text(json.dumps(result, indent=2))
            temp.replace(result_path)
            return DcForecast(site_id, at_s, kw, "opendc3")
