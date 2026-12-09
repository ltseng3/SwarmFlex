# Federation protocol and safety invariants

## V1 wire messages

All messages contain `kind`, `schema_version`, `sender`, `receiver`, `correlation_id`, `sent_at_s`, and a typed payload. Typical message types: `flex.query`, `flex.reserve`, `flex.arm`, `flex.activate`, `flex.release`, and `flex.reply`.

An offer provides `site_id`, `grid_node`, `capacity_kw`, `ramp_s`, `rebound_kwh`, policy `unit_cost`, `state_version`, and `expires_s`. No job IDs cross the network. `unit_cost` is a research selection score, **not** a monetary market quote.

The site stores the **actual** private job IDs in its reservation; the federation sees only the reservation ID and MW/kW receipt. Physical feasibility is conservatively evaluated at the proposed event start in the toy backend.

## Local state machine

```text
                QUERY -> OFFER (nonbinding)
                            |
                         RESERVE
                            v
                      RESERVED --lease expires--> EXPIRED
                          |  \
                         ARM RELEASE
                          |     \
                          v      v
                         ARMED  RELEASED
                          | \
                  ACTIVATE RELEASE/EXPIRE
                          |        \
                          v         v
                      ACTIVATED   RELEASED/EXPIRED
```

`ARMED` is a staged commitment; **execution occurs only on `ACTIVATE` at the event start**. This is not an atomic distributed transaction. If some activation messages are lost, the platform reports partial delivery explicitly. Delivery may fail even after global negotiation succeeded.

`RESERVED` expires at the negotiation response deadline. `ARMED` expires if the activation boundary is missed. After a site activates and changes its local schedule, release is no longer silently allowed; reversing an executed action would require a new local decision.

The coordinator retries after failures and derives new reservation IDs per attempt (`request_id:attempt-N:site`). A duplicate reservation with identical parameters is idempotent; an existing ID reused with different parameters is rejected. Sites never rely on the coordinator for state recovery.

## Verified by tests in v0.1

- Double claiming the same locally held job through stale offers is rejected.
- Retry attempts do not get confused with old released reservations.
- A lost site during reservation does not cause a speculative activation.
- Partial activation is reported as partial, not rounded up to requested MW.
- Local reservations and completed actions survive SQLite-backed site restart.
- Unarmed reservations expire; stale requests cannot reserve new capacity.
- Unknown senders and mismatched grid nodes are rejected in the in-memory test harness.

## Limitations that remain significant

- No cryptographic authentication. `sender` is a **claim** until mTLS and authorization are implemented. An untrusted WAN must not use the in-memory transport or a stock insecure gRPC setup.
- No proof of standard Byzantine consensus. The bridge preserves the SwarmAgents message shape but this protocol has not been proven BFT-safe.
- No transaction coordinator durability across its own crash. Site journals are durable; the request initiator currently retains decisions in memory.
- No atomic cross-site activation. Sites apply only their authorized local decisions, but the target reduction may be unmet under communication failure.
- No calibrated network power flow, hydraulic solver, or physical feasibility certificate. This demo validates only a per-node request label and a synthetic supervisory gate.
- No live scheduler/hypervisor actuation. A real DC integration requires a locally authorized execution connector and acknowledgement of actual behavior.
- No stable guarantees on coordination latency or simulation fidelity have been measured.

This is the correct baseline for later rigorous partition tests, failure models, policy-aware safety gates, and Byzantine-resilience research.
