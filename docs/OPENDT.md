> **v0.2 update:** This file describes the read-only REST adapter from v0.1. For the new isolated OpenDC-native counterfactual evaluator, upstream installation, live smoke test, and explicit verification boundary, see [OPENDT_NATIVE_INTEGRATION.md](OPENDT_NATIVE_INTEGRATION.md).

# OpenDT integration: strict, replaceable adapter

## Verified capabilities

The upstream OpenDT project exposes `GET /api/power` with `data: [{timestamp, simulated_power, actual_power}]`; power is **Watts**. Its simulator reruns accumulated workload traces in windows and supports dynamic topology and scheduler settings, but its public REST API does **not** provide arbitrary per-job admission, pausing or migration as a general command endpoint.

See:
- https://github.com/atlarge-research/opendt/blob/master/site/docs/services/api.md
- https://github.com/atlarge-research/opendt/blob/master/site/docs/concepts/windowing.md
- https://github.com/atlarge-research/opendt/blob/master/libs/common/odt_common/models/task.py

## What is implemented

`OpenDTObservationAdapter(base_url, epoch_utc, max_staleness_s, sample_interval_s)` implements the `DatacenterSimulator` port in **observation-only** mode:

1. Queries the documented `GET /api/power` endpoint.
2. Aligns UTC timestamps to a configured experiment epoch.
3. Selects the latest sample at or before the requested observation time.
4. Rejects absent or stale observations.
5. Converts the reported `simulated_power` from W to integer kW.
6. Reports only `observe` capability. Calling `evaluate()` raises `CapabilityUnavailable`.

The adapter does **not** alter a live OpenDT instance or assume that changing a configuration performs arbitrary load shedding.

## v0.2 implementation target: a clean local scenario service

We should add a separate site-local `OpenDCScenarioEvaluator` behind the same port, with:

- Private site workload snapshot and monotonic workload/schedule revision.
- A frozen baseline at decision boundary `t`, with committed history immutable.
- An alternative input trace in a new isolated run directory (or supported OpenDC scheduler controls), rather than in-place mutation of accumulated history.
- Explicit task deadline, mobility, priority, GPU and SLA metadata retained in a **local** scheduler domain model.
- Versioned simulation cache keyed by all topology, workload, policy, schedule, and input-revision hashes.
- Baseline/candidate output comparison for power, slowdown, completion times, and rebound.
- Per-run manifest recording simulator version and inputs for reproducibility.

Use OpenDT's existing workload/event and OpenDC runner conventions as inputs, but avoid depending on the OpenDT Python package in `federation.py`, `contracts.py`, or `local.py`.

**Acceptance gate:** A local deferral must change the candidate forecast while leaving the baseline unchanged; two separate OpenDT instances must evaluate distinct private workloads, and the federation must not receive raw task identifiers.

## Switching to another simulator

Create a new class with `capabilities()`, `observe()`, and `evaluate()` matching `ports.DatacenterSimulator`. Add a simulator-specific test fixture, replace the dependency at the composition root, and rerun all federation tests. The federation protocol and local reservations remain unchanged.
