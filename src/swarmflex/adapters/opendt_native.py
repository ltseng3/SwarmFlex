"""OpenDT native OpenDC scenario backend, kept behind DatacenterSimulator.

Runs *isolated* OpenDC experiments through the pinned upstream OpenDT Python
`odt_common` package; never writes to a running OpenDT instance's Kafka topics,
REST control API, task accumulator, or result cache.

Upstream source (commit 21da08c):
 https://github.com/atlarge-research/opendt/blob/master/libs/common/odt_common/odc_runner/runner.py

Heavy OpenDT/Arrow dependencies are imported lazily, so the federation package
runs without them. Tests inject upstream-shaped runtime/Parquet readers.
"""

from __future__ import annotations

import hashlib
import json
import re
import threading
import uuid
from dataclasses import asdict, dataclass, replace
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any, Callable, Mapping, Sequence

from ..ports import CapabilityUnavailable, DcForecast, LocalJob, ScheduleChange


@dataclass(frozen=True, slots=True)
class ComputeProfile:
    """Local/private job resource requirements in OpenDT's native units.

    OpenDT stores memory as MB and CPU capacity/usage as MHz per core.
    Do not equate LocalJob.power_kw with instantaneous simulated consumption:
    OpenDC determines power from its topology and compute workloads.
    """

    cpu_count: int
    cpu_capacity_mhz: float
    mem_capacity_mb: int
    cpu_usage_mhz: float

    def __post_init__(self) -> None:
        if (self.cpu_count <= 0 or self.cpu_capacity_mhz <= 0
                or self.mem_capacity_mb < 0 or not 0 <= self.cpu_usage_mhz <= self.cpu_capacity_mhz):
            raise ValueError("invalid OpenDC compute profile")


def _upstream_runtime() -> tuple[Any, Any, Any, Any]:
    try:
        from odt_common.models import Fragment, Task, Topology
        from odt_common.odc_runner import OpenDCRunner
    except ImportError as exc:
        raise CapabilityUnavailable(
            "OpenDT's odt_common package (including pyarrow) is required for native scenarios; "
            "install the pinned upstream OpenDT shared library and OpenDC executable"
        ) from exc
    return Task, Fragment, Topology, OpenDCRunner


def _parquet_power_rows(path: Path) -> list[dict[str, Any]]:
    try:
        import pandas as pd
        df = pd.read_parquet(path, columns=["timestamp_absolute", "power_draw"])
    except ImportError as exc:
        raise CapabilityUnavailable("OpenDC power output requires pandas and pyarrow") from exc
    return df.to_dict(orient="records")


class OpenDTNativeScenarioAdapter:
    """Scenario evaluator using the same OpenDCRunner as OpenDT's simulator.

    An instance is owned by ONE DC. Raw jobs and profiles never leave that site.
    Only this module imports upstream OpenDT classes. The federation and local
    scheduler depend on DatacenterSimulator, not OpenDT's types or files.

    A forecast runs a new *what-if* workload trace from the experiment epoch.
    It does NOT mutate committed OpenDT execution. Only not-yet-started jobs
    may have their requested starts postponed; in a real deployment acceptance
    by the local workload scheduler remains a separate requirement.
    """

    def __init__(
        self,
        *,
        site_id: str,
        epoch_utc: datetime,
        topology_json: Path,
        runner_executable: Path,
        run_root: Path,
        job_profiles: Mapping[str, ComputeProfile],
        scheduler: str | None = None,
        simulator_revision: str = "OpenDT:21da08cc20fd;OpenDC:bundled",
        max_output_age_s: int = 300,
        run_timeout_s: int = 120,
        runtime_loader: Callable[[], tuple[Any, Any, Any, Any]] | None = None,
        power_reader: Callable[[Path], list[dict[str, Any]]] | None = None,
    ) -> None:
        if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,79}", site_id):
            raise ValueError("unsafe or empty site_id")
        if epoch_utc.tzinfo is None:
            raise ValueError("epoch_utc must have timezone information")
        if max_output_age_s < 0 or run_timeout_s <= 0:
            raise ValueError("invalid simulation timeouts")
        self.site_id = site_id
        self.epoch_utc = epoch_utc.astimezone(UTC)
        self.topology_json = Path(topology_json)
        self.runner_executable = Path(runner_executable)
        self.run_root = Path(run_root)
        self.job_profiles = dict(job_profiles)
        self.scheduler = scheduler
        self.simulator_revision = simulator_revision
        self.max_output_age_s = max_output_age_s
        self.run_timeout_s = run_timeout_s
        self.runtime_loader = runtime_loader or _upstream_runtime
        self.power_reader = power_reader or _parquet_power_rows
        self._lock = threading.RLock()

    def capabilities(self) -> frozenset[str]:
        return frozenset({"observe", "counterfactual"})

    @staticmethod
    def _validated_schedule(
        jobs: Sequence[LocalJob], at_s: int, change: ScheduleChange
    ) -> tuple[LocalJob, ...]:
        if at_s < 0:
            raise ValueError("negative simulation time")
        ids = {job.job_id for job in jobs}
        if len(ids) != len(jobs):
            raise ValueError("duplicate local job ID")
        if not change.new_starts.keys() <= ids:
            raise ValueError("unknown local job in scenario")
        result = []
        for job in jobs:
            new_start = change.new_starts.get(job.job_id, job.start_s)
            if new_start != job.start_s:
                if (not job.movable or job.start_s < at_s
                        or not job.start_s <= new_start <= job.latest_start_s
                        or new_start + job.duration_s > job.deadline_s):
                    raise ValueError("scenario would alter committed past or an ineligible job")
            result.append(replace(job, start_s=new_start))
        return tuple(result)

    def observe(self, site_id: str, at_s: int, jobs: Sequence[LocalJob]) -> DcForecast:
        return self._forecast(site_id, at_s, tuple(jobs))

    def evaluate(
        self, site_id: str, at_s: int, jobs: Sequence[LocalJob], change: ScheduleChange
    ) -> DcForecast:
        updated = self._validated_schedule(jobs, at_s, change)
        return self._forecast(site_id, at_s, updated)

    def _forecast(self, site_id: str, at_s: int, jobs: tuple[LocalJob, ...]) -> DcForecast:
        if site_id != self.site_id or at_s < 0:
            raise ValueError("wrong site or invalid simulation time")
        if not jobs:
            raise CapabilityUnavailable("native scenario requires at least one workload task")
        missing = {job.job_id for job in jobs} - self.job_profiles.keys()
        if missing:
            raise CapabilityUnavailable("missing local compute profiles for: " + ", ".join(sorted(missing)))
        # Bind every scenario to topology contents, resource profiles, local jobs,
        # clock, runner identity, and scheduler; NEVER cache merely by task count.
        topology_bytes = self.topology_json.read_bytes()
        key_data = {
            "site": self.site_id,
            "at_s": at_s,
            "epoch": self.epoch_utc.isoformat(),
            "topology_sha256": hashlib.sha256(topology_bytes).hexdigest(),
            "jobs": [asdict(j) for j in sorted(jobs, key=lambda j: j.job_id)],
            "profiles": {k: asdict(v) for k, v in sorted(self.job_profiles.items())},
            "scheduler": self.scheduler,
            "runner_path": str(self.runner_executable),
            "simulator_revision": self.simulator_revision,
        }
        digest = hashlib.sha256(json.dumps(key_data, sort_keys=True).encode()).hexdigest()
        target = self.epoch_utc + timedelta(seconds=at_s)
        destination = self.run_root / self.site_id / digest
        with self._lock:
            destination.parent.mkdir(parents=True, exist_ok=True)
            cache = destination / "swarmflex_forecast.json"
            if cache.exists():
                record = json.loads(cache.read_text(encoding="utf-8"))
                return DcForecast(site_id, at_s, record["power_kw"], "opendt_native")
            if destination.exists():
                # A previous process may have been interrupted before writing
                # the terminal forecast marker. Its output is not reusable.
                import shutil
                shutil.rmtree(destination)
            if not self.runner_executable.is_file():
                raise CapabilityUnavailable(f"OpenDC executable not installed: {self.runner_executable}")
            Task, Fragment, Topology, OpenDCRunner = self.runtime_loader()
            topology = Topology(**json.loads(topology_bytes))
            native_tasks = []
            for i, job in enumerate(sorted(jobs, key=lambda j: j.job_id), 1):
                p = self.job_profiles[job.job_id]
                duration_ms = job.duration_s * 1000
                native_tasks.append(Task(
                    id=i, submission_time=self.epoch_utc + timedelta(seconds=job.start_s),
                    duration=duration_ms, cpu_count=p.cpu_count,
                    cpu_capacity=p.cpu_capacity_mhz, mem_capacity=p.mem_capacity_mb,
                    fragments=[Fragment(
                        task_id=i, duration=duration_ms, cpu_count=p.cpu_count,
                        cpu_usage=p.cpu_usage_mhz,
                    )],
                ))
            native_tasks.sort(key=lambda task: (task.submission_time, task.id))
            # Using a unique attempt directory avoids serving an incomplete run
            # from the forecast cache if OpenDC fails or is interrupted.
            attempt_dir = destination.parent / f".{digest}.{uuid.uuid4().hex}.partial"
            try:
                runner = OpenDCRunner(opendc_bin_path=self.runner_executable)
                ok, output = runner.run_simulation(
                    tasks=native_tasks, topology=topology, run_dir=attempt_dir,
                    run_number=1, simulated_time=target,
                    timeout_seconds=self.run_timeout_s, scheduler=self.scheduler,
                    exports=("powerSource",), future=False,
                )
                if not ok:
                    raise CapabilityUnavailable("upstream OpenDCRunner reported scenario failure")
                parquet_paths = sorted(Path(output).rglob("powerSource.parquet"))
                if not parquet_paths:
                    raise CapabilityUnavailable("upstream OpenDC run wrote no powerSource.parquet")
                readings: dict[int, float] = {}
                for path in parquet_paths:
                    for item in self.power_reader(path):
                        timestamp_ms = int(item["timestamp_absolute"])
                        watts = float(item["power_draw"])
                        if not 0 <= watts < float("inf"):
                            raise CapabilityUnavailable("invalid OpenDC power sample")
                        readings[timestamp_ms] = readings.get(timestamp_ms, 0.0) + watts
                now_ms = int(target.timestamp() * 1000)
                candidates = [ts for ts in readings if ts <= now_ms]
                if not candidates:
                    raise CapabilityUnavailable("no OpenDC output at or before requested time")
                last = max(candidates)
                if (now_ms - last) / 1000 > self.max_output_age_s:
                    raise CapabilityUnavailable("OpenDC power output too stale")
                power_kw = round(readings[last] / 1000, 6)
                result = {"power_kw": power_kw, "observed_at_ms": last,
                          "input_sha256": digest, "upstream": "opendt-21da08c"}
                # no shared execution state: each run directory is isolated.
                attempt_dir.rename(destination)
                cache.write_text(json.dumps(result, sort_keys=True), encoding="utf-8")
                return DcForecast(site_id, at_s, power_kw, "opendt_native")
            finally:
                if attempt_dir.exists():
                    import shutil
                    shutil.rmtree(attempt_dir)
