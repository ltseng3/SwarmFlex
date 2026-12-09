#!/usr/bin/env python3
"""Two DCs, two local scenarios each, using the uploaded OpenDC 3 CLI.

--prepare-only writes four real OpenDC 3 SDK JSON experiments without a JVM.
--preflight reports availability of built CLI and Arrow.
Default mode invokes the real OpenDC 3 CLI and requires Parquet evidence.
NEVER labels prepared/fake scenarios as simulator execution.
"""
from __future__ import annotations

import argparse
import hashlib
import importlib.util
import json
import os
import sys
from datetime import UTC, datetime
from pathlib import Path
from uuid import uuid4

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from swarmflex.adapters.opendc3 import OpenDC3Profile, OpenDC3Simulator, validate_postponement
from swarmflex.ports import LocalJob, ScheduleChange


def read_site(path: Path, topology_path: Path) -> dict:
    data = json.loads(path.read_text())
    jobs = [LocalJob(**row["job"]) for row in data["workloads"]]
    # The older OpenDT configuration's MB values are explicitly converted to MiB
    # for OpenDC 3's SDK. This local transformation never crosses federation.
    profiles = {}
    for row in data["workloads"]:
        r = row["compute"]
        profiles[row["job"]["job_id"]] = OpenDC3Profile(
            cpu_count=r["cpu_count"], cpu_capacity_mhz=r["cpu_capacity_mhz"],
            memory_mib=round(r["mem_capacity_mb"] * 1000000 / 1048576),
            cpu_usage_mhz=r["cpu_usage_mhz"],
        )
    change = ScheduleChange(data["proposed_new_starts"])
    assert validate_postponement(jobs, int(data["at_s"]), change) != tuple(jobs)
    return {"site_id": data["site_id"], "jobs": jobs, "profiles": profiles,
            "change": change, "at_s": int(data["at_s"]),
            "topology": json.loads(topology_path.read_text())}


def make_adapter(site: dict, root: Path, executable: Path) -> OpenDC3Simulator:
    return OpenDC3Simulator(
        site_id=site["site_id"], topology=site["topology"],
        profiles=site["profiles"], runner_executable=executable,
        run_root=root, scheduler="Mem", export_interval_s=60,
        forecast_offset_s=300, freshness_s=90,
        simulator_revision="user-supplied-opendc-3-source:33cea424ce03",
    )


def prepare(sites: list[dict], out: Path, executable: Path) -> dict:
    manifest: dict = {"status": "PREPARED_ONLY_NOT_EXECUTED", "sites": []}
    for site in sites:
        adapter = make_adapter(site, out, executable)
        changed = validate_postponement(site["jobs"], site["at_s"], site["change"])
        record = {"site": site["site_id"], "scenarios": {}}
        for scenario, jobs in (("baseline", site["jobs"]), ("candidate", changed)):
            digest, doc = adapter.experiment_for(site["at_s"], jobs)
            path = out / "prepared" / site["site_id"] / scenario / "experiment.json"
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(json.dumps(doc, indent=2) + "\n")
            record["scenarios"][scenario] = {
                "file": str(path), "sha256": hashlib.sha256(path.read_bytes()).hexdigest(),
                "scenario_digest": digest, "task_count": len(jobs),
            }
        manifest["sites"].append(record)
    out.mkdir(parents=True, exist_ok=True)
    (out / "prepared_manifest.json").write_text(json.dumps(manifest, indent=2))
    return manifest


def preflight(exe: Path) -> dict:
    return {"compiled_opendc3_cli": exe.is_file() and os.access(exe, os.X_OK),
            "pyarrow_available": importlib.util.find_spec("pyarrow") is not None,
            "pandas_available": importlib.util.find_spec("pandas") is not None,
            "source_archive_sha256": "33cea424ce03be94075bffd73a892c8cbf4ce1a34776ffd9d5a597f128e62b73"}


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--runner", type=Path,
        default=ROOT / "vendor/opendc3/opendc-cli/build/distributions/OpenDCExperimentRunner/bin/opendc")
    parser.add_argument("--out", type=Path, default=ROOT / "runs/opendc3-two-dc")
    parser.add_argument("--prepare-only", action="store_true")
    parser.add_argument("--preflight", action="store_true")
    args = parser.parse_args(argv)
    sites = [
        read_site(ROOT / "examples/two_dc_site_a.json", ROOT / "examples/opendc3_topology_a.json"),
        read_site(ROOT / "examples/two_dc_site_b.json", ROOT / "examples/opendc3_topology_b.json"),
    ]
    assert len({s["site_id"] for s in sites}) == 2
    assert sites[0]["jobs"] != sites[1]["jobs"]
    conditions = preflight(args.runner)
    if args.preflight:
        print(json.dumps({"status": "READY" if all(v for k, v in conditions.items()
                if k != "source_archive_sha256") else "NOT_READY", "checks": conditions}, indent=2))
        return 0 if all(v for k, v in conditions.items() if k != "source_archive_sha256") else 2
    root = args.out / (datetime.now(UTC).strftime("%Y%m%dT%H%M%SZ") + "-" + uuid4().hex[:7])
    manifest = prepare(sites, root, args.runner)
    if args.prepare_only:
        print(json.dumps(manifest, indent=2))
        return 0
    if not all(v for k, v in conditions.items() if k != "source_archive_sha256"):
        (root / "BLOCKED.json").write_text(json.dumps({"status": "BLOCKED_NOT_EXECUTED", "checks": conditions}, indent=2))
        print(json.dumps({"status": "BLOCKED_NOT_EXECUTED", "checks": conditions}, indent=2))
        return 2
    results = []
    try:
        for site in sites:
            adapter = make_adapter(site, root / "actual-runs", args.runner)
            baseline = adapter.observe(site["site_id"], site["at_s"], site["jobs"])
            candidate = adapter.evaluate(site["site_id"], site["at_s"], site["jobs"], site["change"])
            results.append({"site_id": site["site_id"], "baseline_kw": baseline.power_kw,
                            "candidate_kw": candidate.power_kw,
                            "reduction_kw": round(baseline.power_kw - candidate.power_kw, 6)})
        result = {"status": "REAL_OPENDC3_EXECUTED", "sites": results,
                  "combined_reduction_kw": round(sum(r["reduction_kw"] for r in results), 6),
                  "evidence_root": str(root / "actual-runs"),
                  "note": "OpenDC 3 counterfactual admission simulations, not physical DC control"}
        (root / "real_opendc3_results.json").write_text(json.dumps(result, indent=2))
        print(json.dumps(result, indent=2))
        return 0
    except Exception as exc:
        (root / "FAILED.json").write_text(json.dumps({"status": "FAILED", "error": str(exc)}, indent=2))
        raise


if __name__ == "__main__":
    raise SystemExit(main())
