# Architecture: clean boundaries and evolutionary replacement

## 1. Architectural principles

1. **Site autonomy.** Each DC owns its jobs, execution authority, capacity reservations and durable state. Inter-site messages expose only capacity envelopes, not job records.
2. **Dependency inversion.** `ports.py` defines `DatacenterSimulator`, `Transport`, `PowerBackend`, `SupervisoryGateway`. Federation and local scheduling use only those abstract ports.
3. **Two planes.** The federation is an operational *control plane*. The scenario runner, experiment seeds, in-memory message bus, and reporting are a distinct *test plane*. A centralized test runner does not imply centralized job control.
4. **Time is explicit.** Virtual simulation uses integer logical seconds from an experiment epoch. HIL must use real-time timestamps and validity windows. No implicit conversion between simulated and wall time.
5. **Local safety over global liveness.** A failed federation request must not cause an unsafe actuation. Under a partition, local sites retain authority and may refuse/stall.
6. **No performance theater.** The toy DC and static power stubs validate protocol semantics only. No electrical, hydraulic, or OpenDT model fidelity is implied.
7. **Small replaceable units.** No framework-specific base classes, plugin discovery magic, or global singleton state. Dependency injection occurs in the composition root (`demo.py`).

## 2. Dependency graph

```text
                   +-----------------------+
                   | FederationCoordinator |
                   +-----------------------+
                              |
                         Transport
                              |
            +-----------------+----------------+
            |                                  |
   InMemoryTransport                SwarmAgentsMessageBridge
     (test adapter)                    (integration adapter)
            |                                  |
            +------------- SiteAgent ----------+
                               |
                       DatacenterSimulator
                         /            \
                    ToyDC          OpenDT REST          OpenDT Native
                  (functional)     (observe-only)      (counterfactual)
                                      |                     |
                                 REST /api/power     odt_common/OpenDCRunner

 PowerBackend <--- StaticPowerBackend, EmulatedRTDSGateway
 SupervisoryGateway <--- EmulatedRTDSGateway (rejects commands)
```

Note: A real SwarmAgents observer must forward `swarmflex.v1.*` messages into the bridge; this version does not modify upstream SwarmAgents. That is a deliberate, clean integration seam, not a declaration of live interoperability.

## 3. Boundaries and responsibilities

| Module | Owns | Must not own |
|---|---|---|
| `contracts` | Wire-facing coordination data, versions, units | Simulator-specific values |
| `local` | Site private jobs, eligibility and capacity locks | Other sites' jobs |
| `federation` | Request-scope offers, reservations, aggregate negotiation | Local job placement or simulator state |
| `transport` | Delivery, fault injection in tests | Coordination policy |
| `journal` | Per-site durable snapshots and audit log | Global shared locks |
| `adapters/opendt` | OpenDT REST observation API and units/timestamps | Global federation decisions |
| `adapters/opendt_native` | Per-site OpenDC scenario conversion, isolated execution, power result parsing | Federation policy, job-queue sharing |
| `adapters/swarmagents` | Protobuf envelope mapping and callback plumbing | Local policy or physical feasibility |
| `adapters/rtds` | Telemetry ingestion / future RTDS I/O | Real-time electrical protection |
| `demo` | Test wiring, scenario orchestration and metrics | Operational decision authority |

## 4. Simulator substitution contract

`DatacenterSimulator` has three operations:

- `capabilities() -> frozenset[str]`: explicitly reports `observe` and, where implemented, `counterfactual`.
- `observe(site_id, at_s, local_jobs) -> DcForecast`: inspect a site at an unambiguous time.
- `evaluate(site_id, at_s, local_jobs, ScheduleChange) -> DcForecast`: predict a proposed **local** schedule without modifying committed state.

`SiteAgent` advertises flexibility only if the backend reports `counterfactual`; it compares baseline and projected power before reserving jobs. The default `ToyDatacenterSimulator` supports both operations. The OpenDT REST adapter supports observation only. The new OpenDT native adapter uses the upstream `OpenDCRunner` to evaluate isolated local counterfactuals. Real upstream runtime validation is still a gated integration requirement.

To integrate a new simulator, create `adapters/your_simulator.py` implementing the port, supply it to `SiteAgent(twin=...)`, and run the existing federation regression suite plus new simulator contract tests. **Neither the coordinator nor wire schema changes.**

## 5. Scope and next vertical slices

- **v0.1 (shipped):** deterministic multi-DC federation; local admission deferral; SQLite local recovery; mock transport; message bridge and read-only OpenDT; emulated RTDS measurement ingestion.
- **v0.2 (this code):** isolated OpenDC scenario adapter, workload/version-keyed cache and injected-runner contract tests; real upstream binaries and live multi-OpenDT deployment remain to be validated outside this environment.
- **v0.3:** deploy the bridge in actual SwarmAgents processes with authenticated gRPC, persistent grid-agent transaction journal, robust timeout and retry semantics, observability and peer identity.
- **v0.4:** integrate calibrated power network and water conveyance models; multi-rate synchronization and safety assertions.
- **v0.5:** RTDS read-only integration using lab-authorized RSCAD/GTNET setup, measured jitter, time alignment, and closed-loop safety validation before command enablement.

A rollout gate must separate the following distinct claims: **protocol works**, **OpenDT predictions are valid**, **grid/water physics are safe**, **WAN communication is secure**, and **RTDS hardware-in-the-loop timing is validated**.
