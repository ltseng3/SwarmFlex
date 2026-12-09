# SwarmFlex v0.3.0 — OpenDC 3 source integration

This release adds an **OpenDC 3 CLI adapter** for the source archive supplied
by the user. The federation, DC-local schedulers, and RTDS port remain
independent of OpenDC and OpenDT. The old OpenDT-native interface is retained.

**Validation status:** 37 passing automated tests, including mock CLI adapter
contract tests; four OpenDC 3 SDK experiments generated. **No real OpenDC
power trace has been executed here**: Gradle 8.14.4 cannot be downloaded in
this isolated runtime, so the OpenDC binary was not built. See
[`docs/OPENDC3_INTEGRATION.md`](docs/OPENDC3_INTEGRATION.md).

```bash
python scripts/run_two_dc_opendc3.py --prepare-only
python scripts/run_two_dc_opendc3.py --preflight
# On an internet-connected development machine with Java 21:
bash scripts/bootstrap_opendc3.sh /path/to/opendc-master.zip
python -m pip install -e '.[opendc3,dev]'
python scripts/run_two_dc_opendc3.py
```

---

# SwarmFlex v0.2.1 — Real OpenDC two-site execution harness

This version adds an execution-verified two-DC experiment driver while maintaining the simulator-neutral federation port. **No real OpenDC run was completed in the current offline environment.** The local 29-test suite is green; the real runtime preflight remains blocked by missing upstream artifacts and `pyarrow`.

## Execute on a machine with internet access

```bash
bash scripts/bootstrap_opendt.sh
python scripts/run_two_dc_opendc.py --preflight
python scripts/run_two_dc_opendc.py
```

Read [the two-DC execution protocol](docs/TWO_DC_REAL_OPENDC.md) for exact input provenance and success criteria. Site A and B have distinct private workloads in `examples/two_dc_site_a.json` and `examples/two_dc_site_b.json`. Each of four real OpenDC subprocess runs must produce its own metadata and Parquet input/output files before the harness writes a success report.

---

# SwarmFlex

**Federated cyber-physical flexibility coordination — research prototype v0.2.0**

SwarmFlex is an executable reference implementation of a *federated*, **not centralized**, flexibility coordination protocol. Data centers preserve private job queues and local decision authority. A power-domain initiator exchanges only time-bounded flexibility offers, local reservation receipts, and activation acknowledgments.

**Architectural rule:** OpenDT, OpenDC, RTDS, a future home-grown DC simulator, and the SwarmAgents runtime are **adapters**, not dependencies of federation logic. The core imports none of those packages.

> **Scope and safety:** The default demo uses a deliberately simple deterministic DC simulator, an in-memory network, and a synthetic power backend. It is a research protocol demonstration, **not** a validated digital twin, live data-center controller, production-ready secure federation, or RTDS hardware-in-the-loop study. The OpenDT REST adapter observes power, while the new native OpenDT scenario adapter evaluates future-only workload deferral in isolated upstream OpenDCRunner scenarios (requires an OpenDT installation). Neither adapter claims direct control of a real scheduler. The SwarmAgents adapter is a tested message bridge; deployment into real SwarmAgents processes requires registering its observer callback and configuring authenticated transport.

## v0.2: OpenDT native integration and reproducible upstream test path

**New:** `swarmflex.adapters.opendt_native.OpenDTNativeScenarioAdapter` implements the same simulator-neutral `DatacenterSimulator` interface. It dynamically imports OpenDT's **actual** `odt_common` Task/Fragment/Topology models and OpenDCRunner, converts private workload proposals to native scenarios, and parses OpenDC power predictions. Upstream OpenDT is pinned to commit `21da08cc20fdbc391780b0800bf83fdfb2695e90`.

- `python -m pytest -q`: all local controlled-runner and federation tests.
- `bash scripts/bootstrap_opendt.sh`: obtain pinned upstream OpenDT on a networked machine, and install its Python dependencies.
- `python scripts/run_opendt_native.py --config examples/opendt_native_case.json`: **real** upstream OpenDCRunner what-if scenario (requires bootstrap).
- `python scripts/smoke_live_opendt.py --url http://localhost:3001`: **real** OpenDT REST smoke test (requires running OpenDT services).

**Verification boundary:** This execution environment cannot access GitHub from the terminal, run Docker, or install `pyarrow`. The v0.2 integration code and injected-runner tests have been executed; **the full upstream OpenDC simulator and OpenDT services have not been run here**. See [native integration, exact requirements and test matrix](docs/OPENDT_NATIVE_INTEGRATION.md) and [ADR-002](docs/ADR-002-opendt-native-scenarios.md).

## Quick start

Python 3.11+ is sufficient for the core. From this folder:

```bash
python -m pip install -e .
swarmflex-demo --scenario normal
swarmflex-demo --scenario recover --output recovery.json
swarmflex-demo --scenario partition
swarmflex-demo --scenario activation_loss
python -m pip install -e '.[dev]'
pytest
```

Without installing:

```bash
PYTHONPATH=src python -m swarmflex.demo --scenario normal
PYTHONPATH=src pytest -q
```

All demos produce JSON showing site-specific baseline and post-activation power, reservation receipts, message counts, and a privacy-preserving transport trace (no private jobs in messages).

| Scenario | What it demonstrates | Expected outcome |
|---|---|---|
| `normal` | Two autonomous DCs reserve deferrable workloads | Both contribute to a validated simulated reduction |
| `partition` | DC-B disappears during reservation | No schedule activates; failure is reported |
| `recover` | Third DC provides alternative capacity after DC-B fails | New per-attempt reservations; substitution works |
| `activation_loss` | DC-B unreachable at activation | **Partial** delivery is reported; no false global success |

The power numbers are synthetic kW and not a calibrated network or OpenDT measurement.

## Architecture at a glance

```
Power-domain initiator (request-scoped; no job queues)
    |
    | Transport port: offers / reservations / arm / activate
    |       ^  InMemoryTransport for CI
    |       ^  SwarmAgentsMessageBridge integration seam
    v
 DC Site A              DC Site B            DC Site C (optional)
 ---------              ---------            --------------------
 private jobs           private jobs         private jobs
 local planner          local planner        local planner
 SQLite journal         SQLite journal       SQLite journal
 DatacenterSimulator    DatacenterSimulator  DatacenterSimulator
      |                      |                    |
 toy / OpenDT / new sim  toy / OpenDT / ...  toy / OpenDT / ...

 Separate power port: StaticPowerBackend -> future RTDS telemetry gateway
 Separate safety gate: validates supervisory telemetry/setpoint envelopes
```

`src/swarmflex/ports.py` is the central interface definition. Replace the DC simulator with any object implementing `DatacenterSimulator` (capabilities / observe / evaluate), without changing `federation.py` or `local.py`.

## What is implemented now

- Versioned, unit-explicit messages (`contracts.py`).
- Autonomous sites with private job admission/deferral plans, independent local state, and SQLite snapshots + audit events (`local.py`, `journal.py`).
- Idempotent local reservations, offer state versioning, lease expiry, explicit arm and activation, failure-aware retries (`federation.py`).
- A protocol transport port; deterministic in-memory network for testing (`transport.py`).
- A message codec and request/reply observer bridge matching SwarmAgents' **actual** `ConsensusMessage` envelope (`adapters/swarmagents.py`).
- A deterministic DC simulator to test algorithms (`adapters/toy_dc.py`).
- **Real OpenDT `GET /api/power` observation adapter** with unit conversion, time alignment, staleness checks, and an explicit `CapabilityUnavailable` for unsupported per-job scenario evaluation (`adapters/opendt.py`).
- Power backend and read-only RTDS emulator ports; out-of-order telemetry rejection and a supervisory safety gate (`adapters/power.py`, `adapters/rtds.py`).
- Reproducible scenarios and regression tests, including site restart recovery.

## What is deliberately not yet implemented

- **Live OpenDT fine-grained scheduling / what-if evaluation.** Requires an additional local scenario runner or a scheduler-aware OpenDC integration. The current adapter does not falsify this capability.
- **A live SwarmAgents deployment.** The bridge implements its protobuf-compatible message shape and observer call flow; a host integration and secure gRPC configuration remain.
- Actual RTDS/RSCAD/GTNET interfaces, synchronizing real-time telemetry with physical lab equipment, or actuation permissions.
- Physically calibrated power and hydraulic solvers; the initial power domain uses a synthetic stub and the water-domain port is a planned subsequent extension.
- Formal Byzantine agreement, atomic cross-organization commits, production key management, secure WAN transport, or execution guarantees under arbitrary partitions.
- Running-job preemption, checkpointing, migration, and arbitrary live workload changes inside OpenDT/OpenDC.

Read [Architecture](docs/ARCHITECTURE.md), [Protocol and Safety](docs/PROTOCOL.md), [OpenDT Adapter Guide](docs/OPENDT.md), [RTDS Roadmap](docs/RTDS.md), and [ADR-001](docs/ADR-001.md).

## External sources inspected

- [OpenDT repository](https://github.com/atlarge-research/opendt)
  - [`GET /api/power` documented interface](https://github.com/atlarge-research/opendt/blob/master/site/docs/services/api.md)
  - [Cumulative windowed simulation](https://github.com/atlarge-research/opendt/blob/master/site/docs/concepts/windowing.md)
  - [Task model](https://github.com/atlarge-research/opendt/blob/master/libs/common/odt_common/models/task.py)
- [SwarmAgents `ConsensusMessage` protobuf](https://github.com/swarm-workflows/SwarmAgents/blob/main/swarm/comm/consensus.proto)
- [SwarmAgents observer-based gRPC server](https://github.com/swarm-workflows/SwarmAgents/blob/main/swarm/comm/grpc_server.py)
- [SwarmAgents decentralized pool design (proposal, not shipped)](https://github.com/swarm-workflows/SwarmAgents/blob/main/docs/DECENTRALIZED_POOL_DESIGN.md)

This code is original and does not vendor OpenDT, SwarmAgents, or RTDS dependencies.
