"""Check multi-site execution harness preconditions; not a claim of live OpenDC success."""
from __future__ import annotations

import json
import runpy
from pathlib import Path

import pytest


ROOT = Path(__file__).resolve().parents[1]
SCRIPT = runpy.run_path(str(ROOT / "scripts/run_two_dc_opendc.py"))
read_case = SCRIPT["read_case"]
preflight = SCRIPT["preflight"]


def test_two_cases_have_different_private_jobs_and_legal_future_edits():
    cases = [read_case(ROOT / "examples" / name) for name in
             ("two_dc_site_a.json", "two_dc_site_b.json")]
    assert {x["data"]["site_id"] for x in cases} == {"dc-a", "dc-b"}
    assert cases[0]["data"]["workloads"] != cases[1]["data"]["workloads"]
    assert cases[0]["at_s"] == cases[1]["at_s"] == 600
    assert all(c["changes"].new_starts for c in cases)
    assert sum(len(c["jobs"]) for c in cases) == 6


def test_future_only_changes_are_enforced(tmp_path):
    payload = json.loads((ROOT / "examples/two_dc_site_a.json").read_text())
    payload["at_s"] = 900  # the flexible jobs at t=600 have already started
    p = tmp_path / "illegal.json"
    p.write_text(json.dumps(payload))
    with pytest.raises(ValueError, match="committed past"):
        read_case(p)


def test_preflight_is_truthful_without_upstream_installation():
    cases = [read_case(ROOT / "examples" / name) for name in
             ("two_dc_site_a.json", "two_dc_site_b.json")]
    result = preflight(cases)
    assert "ready" in result and "checks" in result
    assert isinstance(result["ready"], bool)
    assert "dc-a.runner_executable" in result["checks"]
    assert "dc-b.runner_executable" in result["checks"]
