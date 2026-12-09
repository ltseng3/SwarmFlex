# RTDS-compatible co-simulation migration plan

## Fundamental clock boundary

RTDS performs hard real-time electromagnetic-transient simulation. The simulator's internal step rate is independent from the federation's slower supervisory agreement loop. **Never advance an RTDS simulation timestep by waiting for SwarmAgents' quorum/consensus response.**

Use two explicit modes:

| Virtual-time software | Future RTDS HIL |
|---|---|
| Synthetic logical seconds advanced by experiment harness | Samples and actions timestamped against lab-synchronized real time |
| Coarse-step power models can pause at scenario events | RTDS runs continuously, including during WAN partitions |
| Replay with deterministic event order | Instrumented data acquisition, clock drift and latency measurements |
| Faults injected by experiment harness | Lab-authorized RSCAD test controller separated from supervisory I/O |

## Interfaces created today

- `PowerBackend.latest(grid_node, at_s) -> PowerMeasurement` for measured state.
- `SupervisoryGateway.request_setpoint(grid_node, reduction_kw, at_s)` for authorized, validated supervisory commands.
- `PowerMeasurement` includes `measured_at_s`, `voltage_pu`, `active_power_kw`, `quality`, and `source`.
- `EmulatedRTDSGateway` accepts only strictly increasing timestamped samples; it always refuses outbound commands.
- `SupervisorySafetyGate` rejects stale, future-dated, bad-quality or out-of-envelope measurement/setpoint combinations.

## v0.5 hardware integration path

1. Establish model-specific RTDS RSCAD interfaces in a lab: GTNET-SKT or other approved I/O for telemetry; RSCAD automation interface for experiment setup and controlled fault scenarios. Verify exact software/hardware capabilities against installed RTDS version and lab permissions.
2. Build a **read-only** power adapter with bounded buffers, timestamping, unit conversion, quality flags, monotonic sample checks, and clock-alignment monitoring.
3. Compare RTDS telemetry against software power-model outputs for identical feeder disturbances; measure end-to-end age, jitter, packet loss, and time-domain alignment.
4. Implement a **separate** control gateway with permitted setpoints, source authorization, hard limits, rates, deadline, operator interlock, and explicit safe fallback.
5. Perform authorized laboratory command tests with a local RTDS protection controller maintaining all subsecond safety functions.
6. Only after verified safe operation, connect the gateway to the federation's approved commitments in supervised/shadow mode.

## Failure behavior

- Missing telemetry => invalidate flexibility estimates and withdraw affected offers.
- Lost WAN / Swarm quorum => local RTDS simulation and protection continue; do not issue unverified commands.
- Late setpoint => reject rather than apply to a new control epoch.
- Contradictory measurements => mark quality invalid, request independent verification, fail safe.
- RTDS experiment fault control => **different credentials and process** from routine energy coordination.

The current emulator is deliberately not a hardware interface. HIL readiness should be tested by plugging a read-only RTDS driver into the existing power port, without changing `federation.py`.
