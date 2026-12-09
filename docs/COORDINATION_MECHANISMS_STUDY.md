# SwarmFlex v0.5 — Why and when do federated infrastructure agents help?

**Study status:** Three-site OpenDC physics verified; deterministic federation protocol exercised with three real OpenDC adapters; coordination regimes and WAN timing studied in **explicitly modeled** experiments. This is a research prototype, not an operational performance or reliability claim.

## Executive findings

1. **Diverse independent sites can pool flexibility:** genuine OpenDC minimum sampled reductions during a 30-minute request are DC A = **1.4322 kW**, DC B = **1.2637 kW**, and heterogeneous DC C = **1.1219 kW**; the combined ceiling is **3.8178 kW**. Neither one site nor the original two sites can reach 3 kW; three can.
2. **Adaptation beats fixed quotas when capacity changes:** for a 2 kW request, an assumed independent site outage probability of 15%, and 20% local-SLO menu restrictions, **exact state enumeration** gives **88.65%** feasibility for adaptive federation against **53.50%** for prearranged quotas (**+35.15 percentage points**). An independent seeded 1,000-trial check gives 90.6% versus 56.3%. These are *scenario-model probabilities*, not measured reliability.
3. **Federated greedy negotiation approaches a menu-oracle in this small test:** for a 3 kW request, its disruption cost is **190 synthetic bid units** and **92.5 postponed job-hours**, versus the ideal menu optimizer's **189.25** units and **90.0** job-hours. Fixed prearranged quotas use **208** bid units and **102.5** job-hours. The oracle is a benchmark with instant full offer-menu knowledge—not a proposal to centralize private job queues.
4. **Actual protocol fallback demonstrated:** an in-memory, three-agent SwarmFlex negotiation using the real OpenDC backends accepts a 3 kW request (3.8178 kW delivered in sampled simulation). With DC A unreachable **before negotiation**, DC B and DC C satisfy a 2 kW request (2.3856 kW sampled). This does not test a failure during activation, live gRPC networking, or Byzantine behavior.
5. **Location and time can negate the benefit:** if DC A is offline and only an east feeder needs 1.75 kW, east-feeder DC B can supply only 1.2637 kW; remote DC C is not allowed to rescue that local feeder. A modeled 120 s decision deadline can also be missed at high WAN RTT, even with sufficient physical capacity.
6. **Water storage changes the feasible domain:** a deliberately simple pump at 0.6 L/s, 60 m head, 60% efficiency consumes 0.5886 kW; stopping it for 30 minutes requires **1.08 m³** usable storage. An east-feeder 3.1 kW relief request exceeds DC A+B's 2.6959 kW, but becomes feasible at **3.2845 kW** with ≥1.08 m³ pump buffer. This pump is **analytical**, not an OpenDC or hydraulic-network simulation.
7. **Load shifting does not erase energy:** all three DCs together can move approximately **1.909 kWh** out of the 30-minute interval, with a compensating post-window energy rebound in the real OpenDC output. Power/water coordination must account for the rebound profile and subsequent grid stress.

## What was actually executed?

| Evidence class | Implementation | What it establishes |
|---|---|---|
| **Real native DC simulation** | OpenDT-bundled `OpenDCExperimentRunner` + bundled Parquet JARs | Per-site power/energy predictions for independent synthetic schedules |
| **Real in-process SwarmFlex protocol** | `FederationCoordinator`, `MeasuredFlexSiteAgent`, local SQLite journals, `InMemoryTransport` | Successful offers, leases, arming, activation, unreachable-site exclusion |
| **Trace-driven policy experiments** | Nominal/static quotas; federated marginal-cost offers; exact full-menu optimizer | Scheduling capacity, possible deferral burden, dispatch and policy sensitivities |
| **Exact uncertainty-state enumeration** | All 5³ site states, probability-weighted | Assumption-conditional success probabilities for each request/outage pair |
| **Monte Carlo verification** | 1,000 seeded trials per outage probability; 20% chance of local cap restrictions | Checks the exact probability calculation and adds sampled operational metrics |
| **Illustrative timing model** | Three sequential RTTs, 5 s local decision, extra RTT on assumed outage | How response deadlines can overturn a pooling advantage; **not actual WAN timing** |
| **Toy water model** | Hydraulic power + storage mass balance | Cross-domain feasibility dependence; **not hydraulic transient or pipe-network validation** |

## Workload and power parameters

| Site | Servers | Essential jobs | Flexible batch jobs | Deferrable workload | Native sampled maximum |
|---|---:|---:|---:|---|---:|
| DC A | 150 | 50 | 85 | 16 cores, 1,900 MHz per core | 1.4322 kW |
| DC B | 120 | 35 | 75 | 16 cores, 1,900 MHz per core | 1.2637 kW |
| DC C | 120 | 25 | 90 | 40 high (1,900 MHz), 30 medium (1,250 MHz), 20 low (650 MHz); 16 cores/job | 1.1219 kW |

Each flexible job lasts 60 minutes, begins at minute 30 in its baseline, and can instead begin at minute 60. Essential jobs are fixed. The 30-minute grid-response interval is minutes 30–60, sampled every 150 seconds. Separate site simulators use the supplied SURF example hardware/CPU power model, with each site's own private workload. All workloads are synthetic HPC/batch-style jobs with enough hosts to admit them without deliberate oversubscription. Those sizes and a 30-minute deferral are **controlled engineering assumptions** that make the response mechanisms interpretable; they are not validated DC traces. Grid requests are deliberately sized to **this** IT-only kW-scale model, not assumed to be production MW demand response.

The original 12 DC-A/DC-B native scenarios and five previous intensity scenarios are preserved. This study adds **six native DC-C scenarios**, with separate Parquet evidence and hashes, and runs the three-site federation protocol against real OpenDC backends. Local scenario menus preserve only externally offerable reductions, cost and rebound. Raw job IDs are never in coordination trace messages.

## Counterfactual policies and fairness of comparison

- **Fixed quota baseline:** An operator allocates a request in proportion to the three sites' **nominal maximum** reduction, as prearranged obligations. Each local site independently delivers its assigned quota if allowed by its actual capacity. If a site goes offline or shrinks local flexibility, its quota is not redistributed. This is a reasonable but intentionally *nonadaptive* baseline, not the strongest conceivable static controller.
- **Federated offers:** Sites advertise a finite set of power, rebound, and opportunity-cost tiers; the request-scoped coordinator greedily takes the next best marginal cost/kW tier. Local queues, workload identifiers, and actual scheduling decisions stay private. This **study policy** is separate from the existing integer-kW SwarmFlex reservation engine; the latter is tested in the dedicated three-site protocol experiment. The policy uses no measured WAN timing.
- **Menu oracle:** Enumerates all combinations of current offer tiers and chooses least cost meeting the request. Assumes immediate, complete, accurate site offers and no transaction overhead. It cannot create physics that is not offered. It is an upper benchmark for dispatch quality, not evidence that centralization is worse.

Cost is a **synthetic economic bid proxy**: units per deferred job = 1.00 at DC A, 1.15 at DC B, 0.90 at DC C. For an easier-to-interpret second metric, each postponed job represents 30 *job-minutes* of deferral (not necessarily 30 minutes of added completion delay for every job). Different job weights or SLO constraints would change cost rankings and must be studied separately.

## Uncertainty and capacity-availability assumptions

Each DC is independently offline with an assumed probability p (0%–40%). Conditional on being online, it has an 80% chance of offering its full native menu and a 20% chance of restricting its local menu to one of tiers 2, 3, or 4, chosen uniformly. These restrictions represent private policy/SLO decisions, **not physical equipment failure rates**. For the exact study, each site has five states: offline, full, restricted tier 2/3/4. The analytic success probability is a weighted sum over all 125 joint states; the seeded Monte Carlo is only a cross-check. The failures are known before request negotiation—not failures during activation or network attacks.

This controlled regime is where adaptive negotiation often benefits: **enough total physical capacity exists**, but prearranged allocations no longer match which sites can respond. The maximum advantage in the scanned grid occurs at p = 40%, request 1.25 kW: 79.97% adaptive versus 21.60% static (**+58.37 pp**). Do not generalize the numeric percentage beyond its stylized assumptions.

At p = 15%, request 2 kW, the exact calculation is 88.65% adaptive versus 53.50% static. The greedy feasibility is the same as the oracle when no communication deadline is imposed, because its monotonic tier offers eventually reach every available maximum. Its **cost** is not always optimal; see the 3 kW example.

## Communication can defeat otherwise feasible coordination

The deadline sensitivity is an **assumed three-phase request/ack control-plane model**, not measured network results. A valid adaptive decision takes `5 s + 3 × RTT`, plus one extra RTT for the illustrative outage-retry case. Fixed quotas and the ideal oracle are modeled with zero control-plane delay to isolate the cost of communication. Under a 120 s deadline and an outage-retry case, 25 s RTT yields a 105 s decision and is feasible; 30 s RTT yields 125 s and misses the deadline. Under that condition the no-communication baseline can sometimes be preferable even if its nominal allocation is inefficient.

We deliberately avoid modeling an arbitrarily fast protection loop through multiagent negotiation. RTDS and subsecond grid transients must use local deterministic controls; these coordination mechanisms are supervisory.

## Why the geography matters

DC A and DC B are hypothetically on an **east** feeder and DC C on a **west** feeder. For a transmission-wide demand relief request, west-side reductions may help. For a voltage/thermal constraint confined to the east feeder, they do not automatically count. With DC A unavailable and a 1.75 kW request, the grid-wide pool DC B+C can deliver 1.9377 kW, but the east feeder has only DC B's 1.2637 kW. A future power backend should calculate **locational sensitivity**, feeder voltage/thermal feasibility, and network constraints rather than using these hard-coded groups.

## Why the water example is useful

The pump is an independent site-level *flexibility offer* with a local storage safety rule. Its electrical power follows `rho*g*flow*head/eta` = 0.5886 kW using water density 1,000 kg/m³, 60 m head, flow 0.0006 m³/s, efficiency 0.60. Interrupting it for 1,800 s requires 1.08 m³ usable tank buffer. With 0.7 m³, it offers nothing for the **entire** half-hour request (even though shorter interruption might be possible). With 1.2 m³, the pump can offer 0.5886 kW and would need to replenish approximately 0.2943 kWh of pumping energy later. The model ignores pump ramps, pressure dynamics, reservoir topology, hydraulic losses, and water-quality/service requirements. It is a test of the **negotiation interface and constraint logic**, not water-system evidence.

## Rebound is a scheduling coordination opportunity

The native three-site full-deferral power traces show a minimum 3.8178 kW reduction during minutes 30–60, and approximately 1.9089 kWh moved out of that interval. A corresponding rebound follows the original jobs' completion. The visualized time trace excludes the terminal OpenDC stop-event sample at 150 minutes, which is not a normal power interval. There is no evidence of an IT energy saving. The next meaningful optimization is to treat post-event rebound as another capacity-constrained **time-indexed** commitment. This suggests a multi-horizon tradeoff: maximizing immediate reduction can worsen the subsequent ramp/peak; meeting both windows requires temporal negotiation, not a scalar MW auction.

## Figures

1. `plots/coordination_mechanisms/01_native_site_flexibility.png` — actual per-site simulator flexibility curves.
2. `02_coordination_regime_heatmap.png` — exact success-probability advantage by demand and site outage probability.
3. `03_outage_robustness.png` — exact success rate and seeded 1,000-trial checks for 2 kW.
4. `04_workload_disruption_cost.png` — postponed job-hours, assuming bid tiers and 30-minute delays.
5. `05_coordination_latency_tradeoff.png` — assumed timing deadlines and RTT; not WAN measurements.
6. `06_grid_location_matters.png` — illustrative feeder constraints.
7. `07_water_storage_coupling.png` — stylized pump flexibility requires enough water buffer.
8. `08_real_opendc_rebound.png` — actual three-site OpenDC IT-demand baseline vs postponed jobs.

## Tests, outputs, reproducibility

The original SwarmFlex protocol, failure, adapter and OpenDC native-runner tests remain intact. The new tests verify physics-menu provenance, monotonic sample-level response, oracle dominance, infeasibility rejection, static quota failure under restricted site menus, location feasibility, storage threshold, exact-vs-Monte-Carlo agreement, and combined native energy conservation. A separate real three-site protocol run validates the existing in-process negotiation and an unreachable agent with genuine OpenDC backends.

Relevant files:

- `experiments/third_site_real.py`: generate six new physical operating points with actual OpenDC.
- `experiments/three_site_federation_real.py`: actual SwarmFlex negotiation against three real OpenDC adapters.
- `experiments/coordination_mechanisms.py`: mechanism comparisons, exact 125-state enumeration and Monte Carlo.
- `experiments/coordination_water_toy.py`: transparent water pump/storage model.
- `experiments/plot_coordination.py`: reproducible plots.
- `results/site_c_120_host/`: six genuine OpenDC input/output runs with hashes.
- `results/real_three_site_protocol/real_three_site_federation.json`: protocol and message counts.
- `results/coordination_mechanisms/`: all scenario CSVs, aggregate native power trace, exact regime grid, assumptions, pump scenarios.
- `tests/test_coordination_mechanisms.py`: explicit study regression tests.

From the extracted project root, after extracting the user-provided OpenDT archive and setting `SWARMFLEX_OPENDT_ROOT` to its extracted `opendt-master` directory, run:

```sh
export PYTHONPATH="$PWD/src:$PWD/experiments"
export SWARMFLEX_OPENDT_ROOT=/path/to/opendt-master
pytest -q
python experiments/third_site_real.py --opendt-root "$SWARMFLEX_OPENDT_ROOT" --out results/third_site_fresh
python experiments/three_site_federation_real.py --opendt-root "$SWARMFLEX_OPENDT_ROOT" --out results/protocol_fresh
python experiments/coordination_mechanisms.py --out results/coordination_mechanisms --trials 1000
python experiments/coordination_water_toy.py --out results/coordination_mechanisms
python experiments/plot_coordination.py --out plots/coordination_mechanisms
```

**Restrictions:** Do not reuse a fresh protocol output directory containing SQLite journals; use another destination. The native adapter caches by scenario content and local upstream path, so a new OpenDT installation will regenerate results. The study archive excludes the full upstream OpenDT binary package; it should be provided separately when rerunning native executable tests. The included outputs are sufficient to rerun the decision/regime plots without any Java dependencies.

## Follow-on hypothesis-driven studies

The most promising next experiments are **(a)** capacity-versus-rebound joint optimization, **(b)** site-local policy and learning under stale/inaccurate offers, **(c)** distributed reservations under message loss and activation failures rather than known pre-request outages, **(d)** grid-topology-sensitive and hydraulic-constrained flexibility certificates, and **(e)** timing comparison of federated and centralized policies with actual authenticated gRPC and RTDS telemetry gateways. We expect decentralized schemes to win on autonomy and fault isolation under suitable assumptions, not to beat a clairvoyant centralized optimum in objective value.
