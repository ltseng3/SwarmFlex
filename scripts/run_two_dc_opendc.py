#!/usr/bin/env python3
"""Run four genuine OpenDC scenarios (baseline/candidate x two isolated DCs).

No fake runner injection, test fixtures, or synthetic power results are used.
Requires the pinned upstream OpenDT `odt_common` module, pyarrow, and the
bundled OpenDCExperimentRunner binary. The script records input/output evidence
and fails without writing a success manifest if execution is incomplete.
"""
from __future__ import annotations

import argparse
import hashlib
import importlib.util
import json
import os
import shutil
import sys
import time
from datetime import UTC, datetime
from pathlib import Path
from uuid import uuid4

# Usable from a checkout even before editable installation.
ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from swarmflex.adapters.opendt_native import ComputeProfile, OpenDTNativeScenarioAdapter
from swarmflex.ports import LocalJob, ScheduleChange

PIN = "21da08cc20fdbc391780b0800bf83fdfb2695e90"


def resolve_project_path(value: str) -> Path:
    p = Path(value).expanduser()
    return p if p.is_absolute() else ROOT / p


def read_case(file_path: Path) -> dict:
    data = json.loads(file_path.read_text(encoding="utf-8"))
    required = {"site_id", "epoch_utc", "topology_json", "runner_executable", "at_s", "workloads", "proposed_new_starts"}
    missing = required - data.keys()
    if missing:
        raise ValueError(f"{file_path}: missing fields {sorted(missing)}")
    jobs = [LocalJob(**row["job"]) for row in data["workloads"]]
    if not jobs or len(set(j.job_id for j in jobs)) != len(jobs):
        raise ValueError(f"{file_path}: job set must be nonempty and job IDs unique")
    profiles = {row["job"]["job_id"]: ComputeProfile(**row["compute"]) for row in data["workloads"]}
    at_s = int(data["at_s"])
    changes = ScheduleChange({str(k): int(v) for k, v in data["proposed_new_starts"].items()})
    if not changes.new_starts:
        raise ValueError(f"{file_path}: candidate needs at least one workload change")
    proposed = OpenDTNativeScenarioAdapter._validated_schedule(jobs, at_s, changes)
    if tuple(jobs) == proposed:
        raise ValueError(f"{file_path}: candidate leaves schedule unchanged")
    epoch = datetime.fromisoformat(data["epoch_utc"].replace("Z", "+00:00"))
    if epoch.tzinfo is None:
        raise ValueError(f"{file_path}: epoch_utc must be timezone-aware")
    return {"file": file_path, "data": data, "jobs": jobs, "profiles": profiles,
            "at_s": at_s, "changes": changes, "epoch": epoch}


def preflight(cases: list[dict]) -> dict:
    # Deliberately check real dependencies, not mock test substitutes.
    status = {"java": bool(shutil.which("java")),
              "pyarrow": importlib.util.find_spec("pyarrow") is not None,
              "upstream_odt_common": importlib.util.find_spec("odt_common") is not None}
    for c in cases:
        data = c["data"]
        site = data["site_id"]
        runner = resolve_project_path(data["runner_executable"])
        topology = resolve_project_path(data["topology_json"])
        status[f"{site}.runner_executable"] = runner.is_file() and os.access(runner, os.X_OK)
        status[f"{site}.topology_json"] = topology.is_file()
    return {"ready": all(status.values()), "checks": status, "upstream_pin": PIN}


def evidence_dir(site_dir: Path, before: set[Path]) -> Path:
    after = set(site_dir.glob("*/swarmflex_forecast.json"))
    new = after - before
    if len(new) != 1:
        raise RuntimeError(f"Expected one newly executed OpenDC scenario, got {len(new)} in {site_dir}")
    run = next(iter(new)).parent
    needed = ["metadata.json", "input/topology.json", "input/experiment.json",
              "input/now/tasks.parquet", "input/now/fragments.parquet",
              "output/now/powerSource.parquet"]
    for rel in needed:
        if not (run / rel).is_file():
            raise RuntimeError(f"Missing upstream simulation artifact: {run / rel}")
    return run


def summarize_run(run: Path) -> dict:
    model_path = run / "output/now/powerSource.parquet"
    forecast = json.loads((run / "swarmflex_forecast.json").read_text())
    metadata = json.loads((run / "metadata.json").read_text())
    return {"directory": str(run), "input_hash": forecast["input_sha256"],
            "observed_at_ms": forecast["observed_at_ms"],
            "power_source_sha256": hashlib.sha256(model_path.read_bytes()).hexdigest(),
            "power_source_bytes": model_path.stat().st_size,
            "opendc_run_number": metadata["run_number"]}


def execute_case(c: dict, run_root: Path) -> dict:
    data = c["data"]
    site_id = data["site_id"]
    simulator = OpenDTNativeScenarioAdapter(
        site_id=site_id, epoch_utc=c["epoch"],
        topology_json=resolve_project_path(data["topology_json"]),
        runner_executable=resolve_project_path(data["runner_executable"]),
        run_root=run_root, job_profiles=c["profiles"], scheduler=data.get("scheduler"),
        simulator_revision=f"OpenDT:{PIN};OpenDC:bundled",
        max_output_age_s=int(data.get("max_output_age_s", 300)),
        run_timeout_s=int(data.get("run_timeout_s", 120)),
    )
    site_dir = run_root / site_id
    before = set(site_dir.glob("*/swarmflex_forecast.json"))
    t = time.perf_counter()
    baseline = simulator.observe(site_id, c["at_s"], c["jobs"])
    baseline_elapsed = time.perf_counter() - t
    baseline_run = evidence_dir(site_dir, before)
    before = set(site_dir.glob("*/swarmflex_forecast.json"))
    t = time.perf_counter()
    candidate = simulator.evaluate(site_id, c["at_s"], c["jobs"], c["changes"])
    candidate_elapsed = time.perf_counter() - t
    candidate_run = evidence_dir(site_dir, before)
    return {
        "site_id": site_id,
        "private_job_count": len(c["jobs"]),
        "scenario_time_s": c["at_s"],
        "baseline_power_kw": baseline.power_kw,
        "candidate_power_kw": candidate.power_kw,
        "estimated_change_kw": round(baseline.power_kw - candidate.power_kw, 6),
        "elapsed_wall_seconds": {"baseline": round(baseline_elapsed, 3), "candidate": round(candidate_elapsed, 3)},
        "evidence": {"baseline": summarize_run(baseline_run), "candidate": summarize_run(candidate_run)},
    }


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--site-a", type=Path, default=ROOT / "examples/two_dc_site_a.json")
    ap.add_argument("--site-b", type=Path, default=ROOT / "examples/two_dc_site_b.json")
    ap.add_argument("--out", type=Path, default=ROOT / "runs/two-dc-opendc")
    ap.add_argument("--preflight", action="store_true", help="Check prerequisites only; do not run simulations")
    args = ap.parse_args(argv)
    cases = [read_case(args.site_a), read_case(args.site_b)]
    if cases[0]["data"]["site_id"] == cases[1]["data"]["site_id"]:
        raise ValueError("Two independently named DCs are required")
    if cases[0]["data"]["workloads"] == cases[1]["data"]["workloads"]:
        raise ValueError("Two distinct private workloads are required")
    if cases[0]["at_s"] != cases[1]["at_s"] or cases[0]["epoch"] != cases[1]["epoch"]:
        raise ValueError("Two sites must use the same experiment epoch and simulation boundary")
    check = preflight(cases)
    if args.preflight or not check["ready"]:
        print(json.dumps({"kind": "opendc_preflight", **check}, indent=2))
        return 0 if args.preflight and check["ready"] else 2
    run_root = args.out.resolve() / (datetime.now(UTC).strftime("%Y%m%dT%H%M%SZ") + "-" + uuid4().hex[:8])
    run_root.mkdir(parents=True, exist_ok=False)
    try:
        results = [execute_case(c, run_root) for c in cases]
        report = {
            "status": "REAL_OPENDC_EXECUTED",
            "upstream_revision": PIN,
            "run_root": str(run_root),
            "sites": results,
            "combined_baseline_kw": round(sum(s["baseline_power_kw"] for s in results), 6),
            "combined_candidate_kw": round(sum(s["candidate_power_kw"] for s in results), 6),
            "combined_change_kw": round(sum(s["estimated_change_kw"] for s in results), 6),
            "interpretation": "Four isolated OpenDC counterfactual simulations. Not live job preemption, migration, or federated execution.",
        }
        outfile = run_root / "real_opendc_results.json"
        outfile.write_text(json.dumps(report, indent=2), encoding="utf-8")
        print(json.dumps(report, indent=2))
        return 0
    except Exception as exc:
        failure = {"status": "FAILED", "error": str(exc), "run_root": str(run_root)}
        (run_root / "FAILED.json").write_text(json.dumps(failure, indent=2))
        raise


if __name__ == "__main__":
    raise SystemExit(main())
