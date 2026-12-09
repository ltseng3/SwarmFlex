# OpenDT native integration (v0.2)

## Status and upstream pin

Upstream repository: https://github.com/atlarge-research/opendt (default branch `master`)

Reviewed upstream commit: `21da08cc20fdbc391780b0800bf83fdfb2695e90` (October 31, 2026).

The adapter calls the actual upstream `odt_common.odc_runner.OpenDCRunner`, with upstream `Task`, `Fragment`, and `Topology` model types imported *inside the adapter*. It invokes the runner using the upstream `run_simulation(...)` signature. The upstream runner writes `input/topology.json`, `input/now/tasks.parquet`, `input/now/fragments.parquet`, `input/experiment.json`, and outputs `output/now/powerSource.parquet`. The adapter consumes `timestamp_absolute` (milliseconds since Unix epoch) and `power_draw` (watts), then normalizes to the `DatacenterSimulator` port's integer kW.

This avoids any direct OpenDT dependency in federation, workload planning, contracts, or RTDS integration. The existing REST `OpenDTObservationAdapter` stays available for shadow-mode telemetry.

## Install the real upstream OpenDT code (connected developer machine)

From the **SwarmFlex project root**:

```bash
bash scripts/bootstrap_opendt.sh
```

The bootstrap script clones the exact upstream commit into ignored `vendor/opendt-upstream/`, installs its `odt_common` Python package (requiring `pyarrow`), and verifies the bundled OpenDC runner exists. Java 21 is required for the OpenDC JVM. This clone is NOT included in the SwarmFlex distribution.

For a full OpenDT service with Kafka, Grafana and REST:

```bash
cd vendor/opendt-upstream
make setup
make up
```

Use the upstream instructions and make sure Docker/Compose is available. The native scenario adapter does not require the running OpenDT REST service: it executes **isolated OpenDC what-if runs** through the same upstream runner code instead.

## Run actual OpenDC native what-if evaluation

From the SwarmFlex root:

```bash
python scripts/run_opendt_native.py --config examples/opendt_native_case.json
```

The example uses `workload/SURF/topology.json` from the upstream checkout and a tiny *private* example workload. It evaluates the power difference at a decision boundary for a proposed deferral. The input contains no federation-visible job IDs. Sample numbers are deliberately not asserted until tested on the actual pinned binary.

The actual OpenDT power model is driven by CPU and memory profiles; the `LocalJob.power_kw` number is used for local offers but is NOT a direct input to the OpenDC power simulator. In a calibrated experiment, derive/bound this offered capacity from the OpenDC counterfactual (and include conservative uncertainty margins). The current site planner validates proposed changes against the native backend before accepting a reservation.

## Smoke test the real OpenDT service

Once `make up` has generated at least one complete window:

```bash
python scripts/smoke_live_opendt.py --url http://localhost:3001
```

This checks `/health` and the actual `/api/power` contract without changing any topology or workload. It requires the full OpenDT instance and may have no samples until the replay progresses.

## How v0.2 handles simulation state

1. The local DC agent controls private task admission/deferral; the federation sees offers, not task IDs.
2. Every candidate is generated from a private local workload snapshot.
3. Candidate changes are restricted to movable jobs that have *not started* at the decision boundary. Past tasks and prior execution decisions cannot be edited via the adapter.
4. Each candidate is a fresh isolated upstream OpenDC run. A content-addressed key includes topology bytes, private jobs, resource profiles, scenario time, scheduler, and runner path. Successful results are cached with an explicit terminal marker.
5. OpenDC's output is sampled at or before the requested time and rejected when older than the configured freshness bound. Multi-source rows at the same timestamp are aggregated.
6. Neither the upstream `dc.workload` Kafka topic nor the running digital twin are modified.

**Causality limitation:** OpenDT's `OpenDCRunner` reconstructs each scenario from its trace's beginning. The adapter prevents changes to pre-existing past job start times, but a simulator-internal stochastic scheduler or an altered initial state could still yield a different reconstructed past. True stateful checkpoint/restore and runtime preemption remain outside v0.2.

**Coordination limitation:** The stock `SiteAgent` advertises the sum of local job power estimates and checks the backend when reserving; the offer-generation path does not yet optimize the exact OpenDC sensitivity curve. For publishable research, add a local constrained flexibility search that derives the envelopes from simulator results and explicitly accounts for rebound, deadlines, CPU/memory SLOs, and confidence bounds.

## Tests run here versus tests that remain

| Test | v0.2 status | What it establishes |
|---|---|---|
| Existing v0.1 federation/adapter suite | Pass | No regression in protocol and RTDS emulation |
| OpenDT-native runner input and output contract test | Pass with injected runner | Conversion to upstream model shape and result parsing |
| Two-DC federated scenario through OpenDT-native adapter | Pass with injected runner | End-to-end adapter wiring, private queues, reservations, activation |
| Isolation, caching, future-only edits, failure behavior | Pass with injected runner | Safety guards and deterministic replay expectations |
| Real upstream `odt_common` import and OpenDC subprocess | **Not run here** | Requires upstream checkout, `pyarrow`, JVM and OpenDC executable |
| Actual OpenDT REST service smoke test | **Not run here** | Requires Docker/Compose and replayed workload |
| Performance/accuracy/RTDS hardware-in-the-loop | **Not run** | Requires calibrated scenarios and laboratory assets |

The injected runner writes a JSON fixture using the expected `.parquet` output pathname. It does not claim to exercise Parquet encoding or a real OpenDC executable. The real `power_reader` uses `pandas.read_parquet()` and is only invoked after an actual upstream runner has created the output file.

## Swapping OpenDT out

Implement the existing `DatacenterSimulator` protocol in a new adapter and register it at site construction. Federation contracts, peer messages, `SiteAgent`, and the RTDS `PowerBackend` boundary are unchanged. `ComputeProfile` and upstream `Task`/`Fragment` types belong **only** to `swarmflex.adapters.opendt_native`.

For the later RTDS co-simulation mode, use a separate time bridge: sample RTDS telemetry in real wall-clock time, turn measurements into timestamped supervisory constraints, and never block the RTDS electromagnetic simulation clock on OpenDC scenario execution or Swarm negotiation.
