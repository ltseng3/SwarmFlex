#!/usr/bin/env python3
"""Evaluate private local workload deferral with the actual upstream OpenDCRunner.

Example: python scripts/run_opendt_native.py --config examples/opendt_native_case.json
Requires scripts/bootstrap_opendt.sh to have succeeded on a connected machine.
"""
from __future__ import annotations

import argparse
import json
from datetime import datetime
from pathlib import Path

from swarmflex.adapters.opendt_native import ComputeProfile, OpenDTNativeScenarioAdapter
from swarmflex.ports import LocalJob, ScheduleChange


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--config", type=Path, required=True)
    args = parser.parse_args()
    data = json.loads(args.config.read_text())
    jobs = [LocalJob(**row["job"]) for row in data["workloads"]]
    profiles = {row["job"]["job_id"]: ComputeProfile(**row["compute"])
                for row in data["workloads"]}
    native = OpenDTNativeScenarioAdapter(
        site_id=data["site_id"],
        epoch_utc=datetime.fromisoformat(data["epoch_utc"].replace("Z", "+00:00")),
        topology_json=Path(data["topology_json"]),
        runner_executable=Path(data["runner_executable"]),
        run_root=Path(data.get("run_root", "runs/opendt-scenarios")),
        job_profiles=profiles,
        scheduler=data.get("scheduler"),
        simulator_revision=data.get("simulator_revision", "OpenDT:21da08cc20fd;OpenDC:bundled"),
    )
    at_s = int(data["at_s"])
    baseline = native.observe(data["site_id"], at_s, jobs)
    candidate = native.evaluate(
        data["site_id"], at_s, jobs,
        ScheduleChange(dict(data["proposed_new_starts"])),
    )
    print(json.dumps({
        "site_id": data["site_id"],
        "backend": candidate.backend,
        "baseline_power_kw": baseline.power_kw,
        "candidate_power_kw": candidate.power_kw,
        "estimated_reduction_kw": baseline.power_kw - candidate.power_kw,
        "source": "upstream OpenDT odt_common.OpenDCRunner",
        "caveat": "isolated scenario prediction, not live task control",
    }, indent=2))


if __name__ == "__main__":
    main()
