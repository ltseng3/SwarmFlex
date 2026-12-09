# Milestone 1 — correctness changes (0.6.0)

1. **Combined commitments:** `local.py` rejects intersection between the
   delivery/recovery span of a proposed toy deferral and any reserved, armed or
   activated deferral; previously activated jobs cannot be shifted again.
   Non-additive measured backends are deliberately limited to a single committed
   deferral per site/workload epoch. This conservative policy sacrifices some
   flexibility but prevents unmodeled cross-request interactions. A per-site
   receive lock serializes checks and journal writes. Journal failure reloads
   the durable snapshot when available.
2. **Rebound:** `opendt_bundled.py` requires a common contiguous sample horizon
   that covers actual task completion; missing or unmatched tails reject an
   offer. Energy accounting uses the exported interval energy rather than
   multiplying endpoint power samples by 150 seconds. No zero-fill assumption.
3. **Watt resolution:** `contracts.py` converts public kW inputs to exact integer
   watts. Requests/allocations/ack aggregation use integer arithmetic; model
   offers round down at 1 W after the existing 30 W margin. No new calibration
   of that margin is claimed. Schema 2 and fresh site journals are required.
4. **Activation vs. delivery:** `ActivationResult.confirmed_activation_kw` and
   explicit unknown/failed/activated sites replace the ambiguous serialized
   delivered field. A deprecated read-only alias supports old Python callers.
   `reconcile_activation` reads durable reservation status without reapplying
   a schedule. Actual power is still computed separately in simulator traces.
5. **Completion deadlines:** `LocalJob.deadline_s` defaults to original
   latest-start plus duration and remains fixed across schedule changes.
   `TaskCsv.java` exports raw OpenDC lifecycle columns; the adapter validates
   every task ID, submission, time origin, terminal COMPLETED state, absence
   of reported failures, and completion before its original deadline. Cached
   lifecycle CSV is hashed and revalidated; missing evidence fails closed.
   Measured offers must explicitly certify deadline verification. Point-only
   adapters do not offer this certification.
6. **Packaging:** direct `python -m pytest` includes the experiment import path.
   Added regression cases and real archived lifecycle fixture, CloudLab runbook,
   CI, and the single-source transport harness. Historical archived outputs
   are not overwritten or labeled as fresh v0.6 results.

Local test and archive checks are documented in the accompanying review report.
External Java/Redis execution and live CloudLab deployment remain unverified.
