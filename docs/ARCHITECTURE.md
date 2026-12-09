# SwarmFlex architecture design (v0.6)

**Status:** as implemented at the v0.6 research baseline, with future extension
points explicitly marked. This document complements the
[tutorial](TUTORIAL.md), [CloudLab runbook](CLOUDLAB.md) and
[Milestone 1 engineering notes](MILESTONE1.md).

## 1. Goals and boundaries

Coordinate a time-bounded IT-power reduction across independently managed
sites. Sites own job-level scheduling decisions; the coordinator works with
aggregate offers and reservation status. Preserve reproducible virtual-time
experiments and replaceable model/communication backends.

Non-goals for this release: optimal global scheduling, Byzantine consensus,
atomic cross-site commit, cryptographic workload privacy, production WAN
operation, continuous hard-real-time control, calibrated facility-level
power and live RTDS actuation.

## 2. Component view

```mermaid
flowchart TD
    R["Experiment / flexibility request"] --> C["FederationCoordinator"]
    C --> T["Transport protocol"]
    T --> A["SiteAgent A"]
    T --> B["SiteAgent B"]
    T --> D["SiteAgent C"]
    subgraph SA["Site A: local state"]
      A --> JA["SiteJournal / SQLite"]
      A --> PA["Private jobs and proposed schedules"]
      A --> TA["DatacenterSimulator"]
      TA --> MA["Toy model or OpenDC adapter"]
    end
    subgraph SB["Site B: local state"]
      B --> JB["SiteJournal / SQLite"]
      B --> PB["Private jobs and proposed schedules"]
      B --> TB["DatacenterSimulator"]
    end
    subgraph SC["Site C: local state"]
      D --> JC["SiteJournal / SQLite"]
      D --> PC["Private jobs and proposed schedules"]
      D --> TC["DatacenterSimulator"]
    end
    T -. "optional integration seam" .-> W["SwarmAgents message bridge"]
```

The coordinator is a request-scoped centralized allocation authority, not a
peer-consensus algorithm. Sites independently accept or reject reservations.
The diagram describes logical ownership: the demo and native OpenDC
experiment instantiate all agents in one Python process. A site boundary is
not an OS security boundary in those experiments.

| Layer | Source | Role |
|---|---|---|
| Domain | [contracts.py](../src/swarmflex/contracts.py) | Versioned request, offer, reserve, acknowledgment and wire contracts; exact watt conversions. |
| Ports | [ports.py](../src/swarmflex/ports.py) | Local jobs, schedule changes and simulator/transport/telemetry protocols. |
| Time | [clock.py](../src/swarmflex/clock.py) | Explicit logical or wall clock; virtual clock never runs backward. |
| Coordinator | [federation.py](../src/swarmflex/federation.py) | Query, cost-ordered allocation, reservation, arm, activate and status reconciliation. |
| Site | [local.py](../src/swarmflex/local.py) | Eligibility, private schedule selection, model validation, reservation states. |
| Persistence | [journal.py](../src/swarmflex/journal.py) | Atomic event/snapshot SQLite transaction; per-site recovery. |
| Reference transport | [transport.py](../src/swarmflex/transport.py) | Synchronous in-memory request/reply, metadata trace, deterministic failure injection. |
| Model adapters | [adapters](../src/swarmflex/adapters/) | Toy, OpenDC/OpenDT and external integration boundaries. |
| Experiments | [experiments](../experiments/) | Workload/topology generation, scenario execution and independent reporting. |
| Benchmarks | [benchmark](../benchmark/) | Direct TCP/Redis loopback multi-process transport experiments. |

The core imports its own contracts and structural Python protocols, not Java
simulator classes or external SwarmAgents protobuf classes. Implementations
are injected by the caller. This keeps protocol tests independent of Java.

## 3. Data contracts and units

| Contract | Essential semantics |
|---|---|
| FlexRequest | Unique request ID, grid node, positive kW target, start and duration in seconds, response deadline no later than start. |
| FlexOffer | Site and request IDs, available kW, ramp seconds, rebound kWh, policy cost, state version, expiry. |
| ReserveCommand | Reservation ID, request, exact offer, desired kW, expiry. |
| ReserveAck | Acceptance, reservation ID, reserved kW and reason. |
| WireMessage | Kind, sender, receiver, correlation ID, logical send time, payload and schema version. |
| LocalJob | Private ID, nominal start, duration, modeled power, latest start, movable flag and completion deadline. |
| ScheduleChange | Private mapping of job IDs to postponed start times. |

Public power is kW at exact 1 W resolution; integer watts are used for protocol
aggregation and allocation. Fractional watts, nonfinite and negative powers
are rejected by the conversion helper. Energy is kWh. Default job deadline
is original latest start plus duration; it remains fixed on deferral. The
wire schema is 2, including the SwarmAgents envelope prefix:
`swarmflex.v2.`. Use fresh journals; v1 snapshots are rejected.

No individual job ID, queue, task deadline or trace is needed by the
coordinator. Offers disclose aggregate capacity, energy, cost and timing;
those quantities can themselves reveal information. Private here denotes
data minimization, not differential privacy, encryption or verified secrecy.

## 4. Negotiation and activation

```mermaid
sequenceDiagram
    participant E as Experiment / grid role
    participant C as Coordinator
    participant S as Selected sites
    participant M as Local model
    participant J as Site journal
    E->>C: FlexRequest
    C->>S: flex.query
    S->>M: Evaluate local flexibility (measured path)
    M-->>S: Model forecast and validation
    S-->>C: flex.reply (offer)
    C->>S: flex.reserve
    S->>M: Validate proposed schedule
    S->>J: Persist reservation and event
    S-->>C: flex.reply (ReserveAck)
    C->>S: flex.arm
    S->>J: Persist armed state
    S-->>C: flex.reply (ack)
    C-->>E: NegotiationResult
    Note over E,S: Experiment advances logical clock to request start
    E->>C: activate
    C->>S: flex.activate
    S->>J: Persist changed schedule and activation
    S-->>C: flex.reply (ack)
    C-->>E: ActivationResult
    opt Later status reconciliation
        C->>S: flex.status
        S-->>C: flex.reply (state, reserved kW)
    end
```

Messages are synchronous and sequential in the reference transport. For a
valid request the coordinator queries sites, sorts offers by ascending
policy cost, descending capacity, then site ID, and selects enough aggregate
capacity. Cost is a comparable research-policy score, not a currency price.
Reservations may exceed desired kW because jobs are indivisible. Measured
agents may reserve their entire eligible batch. On reserve/arm failure the
coordinator attempts release and retries excluding the failed site, bounded
by the configured attempt count. Local expiration covers cases where a
release cannot be delivered. This is not an all-or-nothing distributed
transaction; partial failures and stale leases are possible.

```mermaid
stateDiagram-v2
    [*] --> reserved
    reserved --> armed: arm before lease expiry
    armed --> activated: activate at planned second
    reserved --> expired: lease elapsed
    armed --> expired: activation boundary passed
    reserved --> released: release
    armed --> released: release
```

An activated reservation is not undone by release. Repeated accepted
activation and arm requests are idempotent; reservation ID reuse with
different command content is rejected. Expiration is checked on site message
processing, not a background timer. The coordinator caches accepted
decisions in process memory; its state is not persisted. Site events and
snapshots are committed together; a per-site receive lock serializes local
operations and a failed write reloads a prior durable snapshot when
available. This is not crash-proof federation recovery.

Activation requires an accepted negotiation and the exact logical start
second. Explicit virtual time is useful for experiments but cannot establish
wall-clock response time or hard-real-time behavior. The negotiation checks
the response deadline initially and sites validate it; full end-to-end
wall-clock timing and deadline enforcement remain future work.

## 5. Local scheduling and power semantics

A candidate job is movable, not held by another commitment, starts at the
requested boundary, runs for at least the requested duration, and can be
postponed until the request end without violating latest-start or nominal
completion deadline. The current policy defers not-yet-running jobs; it
does not pause or migrate running jobs.

For the toy model, the site selects whole jobs in descending power order,
verifies the counterfactual at the start boundary, and isolates delivery
and recovery intervals of other commitments. Previously activated jobs are
not shifted again. For non-additive measured simulators the site admits at
most one reserved/armed/activated deferral per workload epoch. This
conservative rule prevents unmodeled overlap but limits usable flexibility.

For a given modeled schedule, define delta P(t) = P_baseline(t) -
P_candidate(t), in kW. Positive delta is a reduction; negative delta is
rebound. The toy model is idle power plus the sum of active jobs over
half-open intervals. It has no queue contention or facility dynamics.

### Native OpenDC counterfactual

```mermaid
flowchart LR
    J["Private original workload"] --> B["Baseline OpenDC replay"]
    J --> S["Proposed delayed submissions"]
    S --> C["Candidate OpenDC replay"]
    B --> V["Align interval traces and lifecycle evidence"]
    C --> V
    V --> Q{"Complete horizon and feasible deadlines?"}
    Q -->|yes| O["Sampled reduction and rebound energy"]
    Q -->|no| X["Reject offer"]
    O --> A["Conservative watt-level capacity"]
```

The [bundled adapter](../src/swarmflex/adapters/opendt_bundled.py) invokes
external Java OpenDC via the OpenDT distribution. The baseline and candidate
use the same workload and topology with modified submission times. Native
outputs are parsed and lifecycle evidence checks identity, submission, time
origin, completed state, failure evidence and deadline. Missing or unmatched
horizons fail closed; exported interval energies are used for rebound rather
than estimating them from endpoint power. Cached lifecycle evidence is
hashed and revalidated.

The `WindowFlexibilitySimulator` port requires a result carrying
`guaranteed_sampled_kw`, `rebound_energy_kwh` and
`deadlines_verified`. Measured offers require the deadline certificate
and round the sampled capacity down to watts after the existing 0.03 kW
margin. This is a minimum over exported samples, not a guarantee at every
instant or a measured physical reduction. Point-only adapters cannot certify
full-window flexibility. See [java helpers](../java/) for native data export.

The distinction between quantities is fundamental:

| Quantity | Evidence |
|---|---|
| Requested kW | Grid/experiment target |
| Reserved kW | Accepted local commitments |
| Confirmed activation kW | Site acknowledgment or reconciled activated state |
| Modeled reduction kW | Baseline minus candidate prediction |
| Physical delivery kW | Independent electrical telemetry; not implemented |

Unknown activation status is not a failed execution. A site may execute and
lose its reply, or never receive the command. `reconcile_activation`
queries durable site status without resending activation. A missing or
still-armed status remains unknown. The deprecated Python delivered_kw alias
is acknowledgment-only and is not a serialized measurement.

## 6. Communication and deployment

| Mode | What is actually exercised |
|---|---|
| In-memory | Reference protocol and deterministic toy/native experiments. |
| Direct TCP / Redis benchmark | Three processes on one host; optional synthetic delays and failures. |
| SwarmAgents | Envelope encoding and request/reply bridge over an injected sender; no demonstrated native end-to-end site deployment. |
| RTDS | Read-only/emulated boundary and supervisory interfaces; no live actuation. |

The [SwarmAgents bridge](../src/swarmflex/adapters/swarmagents.py) maps wire
messages to its ConsensusMessage envelope (sender, receiver, message type,
payload and timestamp). It correlates replies over the one-way RPC seam.
Transport is responsible for authenticating peers independently; matching
envelope IDs is not authentication. Keep experiment listeners on loopback or
an isolated lab network; no production network security or consensus
guarantee is claimed.

```mermaid
flowchart TD
    subgraph CL["CloudLab single Ubuntu node (recommended first deployment)"]
      V["Python virtual environment"]
      P["SwarmFlex experiment process"]
      V --> P
      P --> I["InMemoryTransport / site agents"]
      I --> DB["Private per-site SQLite"]
      I --> J["External OpenDT / Java OpenDC runner"]
      J --> O["Local raw simulation outputs"]
      P --> F["Experiment JSON"]
      V --> B["Separate transport benchmark"]
      B --> L["Loopback processes and Redis"]
    end
```

CloudLab setup and verification commands are in [CLOUDLAB.md](CLOUDLAB.md).
A multi-node profile, authenticated transport and an independently validated
grid gateway would be separate work. The static power backend and
supervisory safety gate are lab stubs, not protection equipment.

## 7. Test strategy and extension guidelines

Unit tests cover core contracts, eligibility, scheduling, reservations,
fault outcomes, journal behavior, watt resolution, and adapter validation.
Native integration tests exercise the external runner when installed. The
review ran 88 tests with three native-runner skips; archived evidence audits
do not substitute for fresh OpenDC/Redis runs. See [tests](../tests/) and
[archived evidence policy](ARCHIVE.md).

For a new model, implement the DatacenterSimulator port, declare only
supported capabilities, and add a model-specific integration test. To
participate in measured offers, also implement the window port and certify
actual simulated task deadlines. For a new transport, implement the
request/reply port and test correlation, ambiguous outcomes, and failure
handling; do not change scheduling semantics to match a transport. Keep
experiment observers separate from coordinator inputs.

### Planned, not implemented as validated capabilities

- Combined time-indexed committed schedules and multi-tier offers.
- Rebound-aware scheduling with OpenDC-verified alternative recovery times.
- End-to-end response latency, held-out workloads and calibrated power models.
- Durable coordinator decisions, peer authentication, native SwarmAgents
  deployment and multi-host evaluation.
- Facility power and RTDS electrical co-simulation with independent safety
  validation and telemetry.

These are extension directions, not prerequisites for running the current
single-node shared research baseline.
