# ADR-002: Integrate OpenDT through an isolated native scenario adapter

Status: **accepted for prototype, pending full upstream runtime validation**.

## Decision

Keep `DatacenterSimulator` as the only DC simulation dependency seen by local planners and federation logic. Provide two OpenDT integrations: read-only REST observations, and isolated `OpenDCRunner` what-if scenarios. The latter is lazy-loaded from the installed upstream `odt_common` package and never mutates a running OpenDT service.

## Why

OpenDT can change topology and placement-policy settings dynamically, but its public REST API does not expose arbitrary per-job admission, postponement, or migration. Its simulator reconstructs workload windows from accumulated task traces. A shadow-mode native evaluator allows local counterfactual evaluation without inventing a control endpoint or assuming a centralized queue.

## Consequences

- Requires per-site locally available topology, compute profiles, Java 21 and upstream runner.
- A scenario run is a batch computation, not a hard-real-time co-simulation step.
- The federation remains usable with a different simulator or RTDS without modifications.
- Must subsequently validate real runner behavior, calibration, workload feasibility, scheduler determinism, and runtime costs on actual upstream binaries.
- Commitments remain supervised and site-authorized, not a guarantee that a real local scheduler performed the request.

## Rejected alternatives

- Directly writing private jobs into a shared global queue (violates autonomy).
- Pretending `PATCH /api/control` is a job-level load-shedding endpoint (incorrect contract).
- Forking OpenDT core before establishing an adapter baseline (premature coupling).
- Driving RTDS real-time clock using the batch OpenDC runner (timing and safety mismatch).
