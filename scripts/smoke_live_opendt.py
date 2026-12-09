#!/usr/bin/env python3
"""Opt-in live OpenDT REST contract smoke test; never changes a running twin."""
from __future__ import annotations

import argparse
import json
from urllib.parse import urlencode
from urllib.request import urlopen


def fetch_json(url: str, timeout_s: float):
    with urlopen(url, timeout=timeout_s) as response:
        return json.load(response)


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--url", default="http://localhost:3001")
    parser.add_argument("--timeout", type=float, default=10)
    parser.add_argument("--sample-interval-s", type=int, default=150)
    args = parser.parse_args()
    base = args.url.rstrip("/")
    health = fetch_json(base + "/health", args.timeout)
    power = fetch_json(
        base + "/api/power?" + urlencode({"interval_seconds": args.sample_interval_s}),
        args.timeout,
    )
    assert isinstance(power, dict) and isinstance(power.get("data"), list), power
    data = power["data"]
    assert data, "OpenDT API is responding but has no aligned power samples yet"
    row = data[-1]
    for required in ("timestamp", "simulated_power", "actual_power"):
        assert required in row, f"missing OpenDT API field {required}"
    assert float(row["simulated_power"]) >= 0
    print(json.dumps({"health": health, "samples": len(data), "last_sample": row,
                      "status": "PASS: actual OpenDT REST endpoint exercised"}, indent=2))


if __name__ == "__main__":
    main()
