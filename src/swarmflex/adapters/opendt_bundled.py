"""Real OpenDT-bundled OpenDC executable adapter, without the Python Arrow runtime.

This *site-local* adapter runs independent, deterministic OpenDC experiments using
OpenDT's bundled Java Parquet libraries. It implements the stable DatacenterSimulator
port. External simulator details, subprocess calls, CSV and Parquet never enter the
federation or job-selection layers.

This is an OFFLINE COUNTERFACTUAL simulator; it does not pause an OpenDT service,
control live workloads, or provide a realtime/HIL time advance.
"""
from __future__ import annotations

import csv
import hashlib
import io
import json
import math
import shutil
import subprocess
import threading
import time
import uuid
from dataclasses import asdict, dataclass, replace
from datetime import UTC, datetime
from pathlib import Path
from typing import Mapping, Sequence

from ..ports import CapabilityUnavailable, DcForecast, LocalJob, ScheduleChange
from .opendt_native import ComputeProfile


@dataclass(frozen=True, slots=True)
class PowerSample:
    time_s: int
    power_kw: float
    energy_kwh_in_sample: float


@dataclass(frozen=True, slots=True)
class SimulationTrace:
    site_id: str
    samples: tuple[PowerSample, ...]
    run_path: str
    input_sha256: str
    power_sha256: str
    wall_seconds: float
    deadlines_verified: bool = False
    latest_completion_s: float | None = None


@dataclass(frozen=True, slots=True)
class FlexibilityWindow:
    """Observed reduction over the entire [start, end) interval, 150s sampled.

    The OpenDC power record at t is for the interval (t-150, t]. Every sample
    ending in (start, end] must meet the reduction for conservative capacity.
    In-between-sample dynamics and real-world guarantees are NOT certified.
    """
    site_id: str
    start_s: int
    end_s: int
    guaranteed_sampled_kw: float
    mean_sampled_kw: float
    shifted_energy_kwh: float
    rebound_energy_kwh: float
    samples_checked: int
    candidate: SimulationTrace
    baseline: SimulationTrace
    deadlines_verified: bool = False


class OpenDTBundledAdapter:
    """Site-local OpenDC runner. Compiles helper using JARs *already* in OpenDT.

    Supports point observation and compare-two-schedules over an interval.
    No background tasks, shared DB, REST calls or cross-site workload access.
    """

    EXPORT_S = 150
    HELPER_VERSION = "write-workload-v1-sampling-v2-task-v1"
    HELPERS = ("WriteWorkload.java", "ReadParquet.java", "PowerCsv.java", "TaskCsv.java")

    def __init__(
        self, *, site_id: str, opendt_root: Path, topology_json: Path,
        java_source: Path, run_root: Path, job_profiles: Mapping[str, ComputeProfile],
        epoch_utc: datetime = datetime(2024, 1, 1, tzinfo=UTC),
        scheduler: str = "Mem", timeout_s: int = 180,
    ) -> None:
        if not site_id or not site_id.replace("-", "").replace("_", "").isalnum():
            raise ValueError("invalid site name")
        if epoch_utc.tzinfo is None or timeout_s <= 0:
            raise ValueError("timezone-aware epoch and positive timeout required")
        self.site_id = site_id
        self.epoch_utc = epoch_utc.astimezone(UTC)
        self.epoch_ms = int(self.epoch_utc.timestamp() * 1000)
        self.root = Path(opendt_root).resolve()
        self.topology_json = Path(topology_json).resolve()
        self.java_source = Path(java_source).resolve()
        self.run_root = Path(run_root).resolve()
        self.job_profiles = dict(job_profiles)
        self.scheduler = scheduler
        self.timeout_s = timeout_s
        self.runner = self.root / "opendc/bin/OpenDCExperimentRunner/bin/OpenDCExperimentRunner"
        self.jar_path = self.root / "opendc/bin/OpenDCExperimentRunner/lib"
        self.carbon_trace = self.root / "workload/SURF/carbon_zones/NL.parquet"
        self._lock = threading.RLock()
        self._jar_manifest_digest: str | None = None

    def capabilities(self) -> frozenset[str]:
        return frozenset({"observe", "counterfactual", "window_flexibility", "power_trace"})

    def _verify_install(self) -> None:
        for path in (self.runner, self.jar_path, self.topology_json, self.carbon_trace):
            if not path.exists():
                raise CapabilityUnavailable(f"OpenDT bundled runner prerequisite missing: {path}")
        for name in self.HELPERS:
            if not (self.java_source / name).is_file():
                raise CapabilityUnavailable(f"Java helper missing: {name}")

    def _helper_dir(self) -> Path:
        helper_digest = hashlib.sha256((self._libraries_digest() + "".join(
            hashlib.sha256((self.java_source / n).read_bytes()).hexdigest()
            for n in self.HELPERS)).encode()).hexdigest()
        target = self.run_root / "_java_tools" / helper_digest
        if all((target / Path(name).with_suffix(".class")).is_file() for name in self.HELPERS):
            return target
        target.mkdir(parents=True, exist_ok=True)
        cmd = ["javac", "-proc:none", "-cp", str(self.jar_path / "*"), "-d", str(target)]
        cmd.extend(str(self.java_source / name) for name in self.HELPERS)
        try:
            p = subprocess.run(cmd, capture_output=True, text=True, timeout=90)
        except (OSError, subprocess.TimeoutExpired) as exc:
            raise CapabilityUnavailable("cannot compile OpenDC Java-Parquet bridge") from exc
        if p.returncode:
            raise CapabilityUnavailable(f"OpenDC Parquet bridge compilation failed: {p.stderr[-2500:]}")
        return target

    def _java(self, helper: Path, klass: str, *args: str, timeout: int = 90) -> str:
        cmd = ["java", "-Xmx1g", "-cp", f"{self.jar_path}/*:{helper}", klass, *args]
        try:
            p = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout)
        except (OSError, subprocess.TimeoutExpired) as exc:
            raise CapabilityUnavailable(f"Java bridge command failed: {klass}") from exc
        if p.returncode:
            raise CapabilityUnavailable(f"Java bridge {klass} failed: {p.stderr[-2000:]}")
        return p.stdout

    def _topology(self) -> dict:
        topology = json.loads(self.topology_json.read_text())
        # Local carbon trace file from OpenDT instead of the Docker '/app/...' path.
        for cluster in topology["clusters"]:
            cluster["powerSource"]["carbonTracePath"] = str(self.carbon_trace)
            cluster["name"] = self.site_id
        return topology

    def _libraries_digest(self) -> str:
        """SHA256 over exact bundled libraries; retain once per adapter instance."""
        if self._jar_manifest_digest is None:
            h = hashlib.sha256()
            jars = sorted(self.jar_path.glob("*.jar"))
            if not jars:
                raise CapabilityUnavailable("OpenDC dependency jars not found")
            for path in jars:
                h.update(path.name.encode())
                with path.open("rb") as src:
                    for chunk in iter(lambda: src.read(1024*1024), b""):
                        h.update(chunk)
            self._jar_manifest_digest = h.hexdigest()
        return self._jar_manifest_digest

    def _signature(self, jobs: Sequence[LocalJob]) -> tuple[str, dict]:
        unknown = sorted({j.job_id for j in jobs} - self.job_profiles.keys())
        if unknown:
            raise CapabilityUnavailable(f"missing local compute profiles: {unknown[:3]}")
        if len({j.job_id for j in jobs}) != len(jobs) or not jobs:
            raise ValueError("jobs must be nonempty with unique IDs")
        topo = self._topology()
        fingerprint = {
            "site": self.site_id, "jobs": [asdict(j) for j in sorted(jobs, key=lambda j:j.job_id)],
            "profiles": {k: asdict(self.job_profiles[k]) for k in sorted(j.job_id for j in jobs)},
            "topology": topo, "epoch_ms": self.epoch_ms,
            "scheduler": self.scheduler, "helper_version": self.HELPER_VERSION,
            "runner_sha256": hashlib.sha256(self.runner.read_bytes()).hexdigest(),
            "jar_sha256": self._libraries_digest(),
            "carbon_trace_sha256": hashlib.sha256(self.carbon_trace.read_bytes()).hexdigest(),
            "helper_source_sha256": [hashlib.sha256((self.java_source/n).read_bytes()).hexdigest() for n in self.HELPERS],
        }
        digest = hashlib.sha256(json.dumps(fingerprint, sort_keys=True).encode()).hexdigest()
        return digest, topo

    def trace(self, site_id: str, jobs: Sequence[LocalJob]) -> SimulationTrace:
        if site_id != self.site_id:
            raise ValueError("cross-site scenario access rejected")
        with self._lock:
            self._verify_install()
            digest, topo = self._signature(jobs)
            dest = self.run_root / "sites" / self.site_id / digest
            manifest_path = dest / "manifest.json"
            if manifest_path.is_file():
                m = json.loads(manifest_path.read_text())
                csv_path = dest / "power.csv"
                if hashlib.sha256(csv_path.read_bytes()).hexdigest() != m["power_csv_sha256"]:
                    raise CapabilityUnavailable("simulation cache corrupt")
                samples = self._parse_power(csv_path.read_text())
                task_csv = dest / "task_lifecycle.csv"
                if not task_csv.is_file() or hashlib.sha256(task_csv.read_bytes()).hexdigest() != m.get("task_csv_sha256"):
                    raise CapabilityUnavailable("missing or corrupt cached task lifecycle")
                latest = self._validate_tasks(task_csv.read_text(), jobs)
                return SimulationTrace(site_id, samples, str(dest), digest,
                                       m["power_sha256"], m["elapsed_seconds"], True, latest)
            helper = self._helper_dir()
            attempt = dest.parent / f".{digest}-{uuid.uuid4().hex}.partial"
            attempt.mkdir(parents=True, exist_ok=False)
            start = time.monotonic()
            try:
                records = []
                for ix, job in enumerate(sorted(jobs, key=lambda j:j.job_id), 1):
                    if job.duration_s <= 0:
                        raise ValueError("zero-duration workload")
                    p = self.job_profiles[job.job_id]
                    records.append((ix, self.epoch_ms + job.start_s * 1000,
                        job.duration_s * 1000, p.cpu_count, p.cpu_capacity_mhz,
                        p.mem_capacity_mb, p.cpu_usage_mhz))
                payload = io.StringIO()
                writer = csv.writer(payload, lineterminator="\n")
                writer.writerow(["id", "submission_ms", "duration_ms", "cpu_count", "cpu_capacity_mhz", "mem_mb", "cpu_usage_mhz"])
                writer.writerows(records)
                local_csv = attempt / "site_private_workload.csv"
                local_csv.write_text(payload.getvalue())
                (attempt / "topology.json").write_text(json.dumps(topo, indent=2))
                self._java(helper, "WriteWorkload", str(local_csv), str(attempt))
                output = attempt / "output"
                experiment = {
                    "name": f"{self.site_id}-{digest[:16]}",
                    "topologies": [{"pathToFile": str(attempt / "topology.json")}],
                    "workloads": [{"pathToFile": str(attempt), "type": "ComputeWorkload"}],
                    "outputFolder": str(output),
                    "exportModels": [{"exportInterval": self.EXPORT_S, "filesToExport": ["powerSource", "task"]}],
                    "allocationPolicies": [{"type": "prefab", "policyName": self.scheduler}],
                }
                exp_path = attempt / "experiment.json"
                exp_path.write_text(json.dumps(experiment, indent=2))
                try:
                    proc = subprocess.run([str(self.runner), "--experiment-path", str(exp_path)],
                        capture_output=True, text=True, timeout=self.timeout_s)
                except (OSError, subprocess.TimeoutExpired) as exc:
                    raise CapabilityUnavailable("OpenDC runner timed out or failed to launch") from exc
                (attempt / "runner.log").write_text(proc.stdout + "\n[stderr]\n" + proc.stderr)
                if proc.returncode:
                    raise CapabilityUnavailable(f"OpenDC failed with code {proc.returncode}: {proc.stderr[-900:]}")
                paths = sorted(output.rglob("powerSource.parquet"))
                tasks = sorted(output.rglob("task.parquet"))
                if not paths or not tasks:
                    raise CapabilityUnavailable("OpenDC reported success without both expected parquet outputs")
                # This runner config has a single scenario and seed. Multiple task
                # tables cannot be conflated into a single schedule certificate.
                if len(tasks) != 1:
                    raise CapabilityUnavailable("expected exactly one task table")
                task_text = self._java(helper, "TaskCsv", str(tasks[0]))
                latest = self._validate_tasks(task_text, jobs)
                (attempt / "task_lifecycle.csv").write_text(task_text)
                # For multiple clusters: merge by timestamp across power sources.
                rows: dict[int, tuple[float, float]] = {}
                for path in paths:
                    txt = self._java(helper, "PowerCsv", str(path))
                    for r in csv.DictReader(io.StringIO(txt)):
                        ts = int(r["timestamp_absolute"])
                        w = float(r["power_w"])
                        e = float(r["energy_j"])
                        if not math.isfinite(w) or w < 0 or not math.isfinite(e) or e < 0:
                            raise CapabilityUnavailable("invalid power or energy sample")
                        past_w, past_e = rows.get(ts, (0.0, 0.0))
                        rows[ts] = (past_w+w, past_e+e)
                if not rows:
                    raise CapabilityUnavailable("OpenDC emitted no power measurements")
                samples = tuple(PowerSample((ts-self.epoch_ms)//1000, round(w/1000, 9), round(e/3_600_000, 12))
                    for ts, (w,e) in sorted(rows.items()))
                if any((ts-self.epoch_ms)%1000 != 0 for ts in rows):
                    raise CapabilityUnavailable("non-integer simulator time unsupported")
                text = "time_s,power_kw,energy_kwh_in_sample\n" + "".join(
                    f"{p.time_s},{p.power_kw:.9f},{p.energy_kwh_in_sample:.12f}\n" for p in samples)
                (attempt / "power.csv").write_text(text)
                elapsed = round(time.monotonic()-start,3)
                meta = {"site":site_id,"input_sha256":digest,"power_sha256":hashlib.sha256(paths[0].read_bytes()).hexdigest(),
                        "power_csv_sha256":hashlib.sha256(text.encode()).hexdigest(),"elapsed_seconds":elapsed,
                        "task_csv_sha256":hashlib.sha256(task_text.encode()).hexdigest(),
                        "task_parquet_sha256":hashlib.sha256(tasks[0].read_bytes()).hexdigest(),
                        "deadlines_verified":True,"latest_completion_s":latest,
                        "sample_count":len(samples),"task_count":len(records),
                        "runner":"OpenDT bundled OpenDCExperimentRunner", "run_kind":"actual_java_opendc"}
                (attempt / "manifest.json").write_text(json.dumps(meta, indent=2))
                # Rename after all validation; incomplete outputs never enter the immutable cache.
                dest.parent.mkdir(parents=True, exist_ok=True)
                attempt.rename(dest)
                return SimulationTrace(site_id, samples, str(dest), digest,
                    meta["power_sha256"], elapsed, True, latest)
            finally:
                if attempt.exists():
                    shutil.rmtree(attempt)

    def _validate_tasks(self, text: str, jobs: Sequence[LocalJob]) -> float:
        """Check actual final lifecycle rows against the original private deadlines.

        The pinned runner uses numeric workload IDs and milliseconds relative to
        simulation start. Verify the epoch using timestamp_absolute - timestamp.
        All jobs, including fixed jobs, must finish successfully, not just the
        delayed batch. No private task data enters the federation messages.
        """
        expected = dict(enumerate(sorted(jobs, key=lambda job: job.job_id), 1))
        if not expected:
            raise CapabilityUnavailable("empty task set")
        origin = self.epoch_ms + min(j.start_s for j in jobs) * 1000
        last: dict[int, tuple[int, dict[str, str]]] = {}
        try:
            reader = csv.DictReader(io.StringIO(text))
            required = {"task_id", "timestamp", "timestamp_absolute", "submission_time",
                        "finish_time", "task_state", "num_failures"}
            if not required <= set(reader.fieldnames or ()):
                raise ValueError("missing task lifecycle fields")
            for row in reader:
                task_id = int(row["task_id"])
                ts = int(row["timestamp"])
                absolute = int(row["timestamp_absolute"])
                job = expected[task_id]
                submit = int(row["submission_time"]) + origin
                if (ts < 0 or absolute - ts != origin or
                        submit != self.epoch_ms + job.start_s * 1000 or
                        int(row["num_failures"]) != 0):
                    raise ValueError("task identity, timestamp, or failure mismatch")
                if task_id in last and ts < last[task_id][0]:
                    raise ValueError("out-of-order task rows")
                last[task_id] = (ts, row)
            if last.keys() != expected.keys():
                raise ValueError("missing task output")
            finishes = []
            for task_id, (ts, row) in last.items():
                job = expected[task_id]
                finish = int(row["finish_time"]) + origin
                if (row["task_state"] != "COMPLETED" or
                        finish < self.epoch_ms + (job.start_s + job.duration_s) * 1000 or
                        finish > self.epoch_ms + job.deadline_s * 1000 or
                        finish > ts + origin):
                    raise ValueError(f"task {task_id} incomplete, early or late")
                finishes.append(finish)
            return (max(finishes) - self.epoch_ms) / 1000
        except (KeyError, TypeError, ValueError) as exc:
            raise CapabilityUnavailable(f"task deadline validation failed: {exc}") from exc

    @staticmethod
    def _parse_power(text: str) -> tuple[PowerSample, ...]:
        points = []
        for row in csv.DictReader(io.StringIO(text)):
            vals = PowerSample(int(row["time_s"]), float(row["power_kw"]),
                               float(row["energy_kwh_in_sample"]))
            if not all(math.isfinite(v) for v in (vals.power_kw, vals.energy_kwh_in_sample)):
                raise CapabilityUnavailable("nonfinite cached power data")
            if vals.power_kw < 0 or vals.energy_kwh_in_sample < 0:
                raise CapabilityUnavailable("negative cached power data")
            points.append(vals)
        if not points or any(b.time_s<=a.time_s for a,b in zip(points,points[1:])):
            raise CapabilityUnavailable("empty/out-of-order cached power trace")
        return tuple(points)

    @staticmethod
    def _schedule(jobs: Sequence[LocalJob], at_s: int, change: ScheduleChange) -> tuple[LocalJob,...]:
        from .opendt_native import OpenDTNativeScenarioAdapter
        return OpenDTNativeScenarioAdapter._validated_schedule(jobs, at_s, change)

    def observe(self, site_id: str, at_s: int, jobs: Sequence[LocalJob]) -> DcForecast:
        return self._point(self.trace(site_id, jobs), at_s)

    def evaluate(self, site_id: str, at_s: int, jobs: Sequence[LocalJob], change: ScheduleChange) -> DcForecast:
        return self._point(self.trace(site_id, self._schedule(jobs, at_s, change)), at_s)

    def _point(self, trace: SimulationTrace, at_s: int) -> DcForecast:
        sample = [s for s in trace.samples if s.time_s <= at_s]
        if not sample or at_s-sample[-1].time_s > self.EXPORT_S:
            raise CapabilityUnavailable("OpenDC point data unavailable/stale at requested time")
        return DcForecast(trace.site_id, at_s, sample[-1].power_kw, "opendt_bundled")

    def evaluate_window(self, site_id: str, start_s: int, end_s: int,
                        jobs: Sequence[LocalJob], change: ScheduleChange) -> FlexibilityWindow:
        if end_s <= start_s or start_s < 0 or start_s % self.EXPORT_S or end_s % self.EXPORT_S:
            raise ValueError("invalid sampled window (must align to OpenDC's 150s exports)")
        baseline = self.trace(site_id, jobs)
        candidate = self.trace(site_id, self._schedule(jobs, start_s, change))
        before = {s.time_s:s for s in baseline.samples}
        after = {s.time_s:s for s in candidate.samples}
        checked = list(range(start_s+self.EXPORT_S,end_s+self.EXPORT_S,self.EXPORT_S))
        if not checked or any(t not in before or t not in after for t in checked):
            raise CapabilityUnavailable("power trace lacks a complete requested delivery window")
        diffs = [before[t].power_kw-after[t].power_kw for t in checked]
        if not all(math.isfinite(x) for x in diffs):
            raise CapabilityUnavailable("invalid window flexibility")
        # Conservative guarantee is valid only at the finite observation grid.
        guarantee = min(diffs)
        if guarantee < -1e-6:
            raise CapabilityUnavailable("candidate increases load inside the requested reduction window")
        # Never discard candidate-only tails or silently fill missing bins.
        # The traces must cover a common contiguous horizon through recovery.
        times = sorted(before)
        if any(not math.isfinite(v) or v < 0 for sample in (*baseline.samples, *candidate.samples)
               for v in (sample.power_kw, sample.energy_kwh_in_sample)):
            raise CapabilityUnavailable("invalid power or energy data in trace")
        if (before.keys() != after.keys() or len(before) != len(baseline.samples)
                or len(after) != len(candidate.samples)
                or times != list(range(times[0], times[-1] + self.EXPORT_S, self.EXPORT_S))
                or times[0] > start_s + self.EXPORT_S):
            raise CapabilityUnavailable("power traces lack a common contiguous horizon")
        if (not baseline.deadlines_verified or not candidate.deadlines_verified
                or baseline.latest_completion_s is None or candidate.latest_completion_s is None
                or times[-1] < max(baseline.latest_completion_s, candidate.latest_completion_s)):
            raise CapabilityUnavailable("missing complete task/recovery validation")
        # Energy counters describe the interval; power_draw is a sampled value.
        shift = sum(before[t].energy_kwh_in_sample - after[t].energy_kwh_in_sample for t in checked)
        rebound = sum(max(0., after[t].energy_kwh_in_sample - before[t].energy_kwh_in_sample)
                      for t in times if t > end_s)
        return FlexibilityWindow(site_id, start_s, end_s, max(0.0,guarantee),
                                 sum(diffs)/len(diffs), shift, rebound, len(checked),
                                 candidate, baseline, True)
