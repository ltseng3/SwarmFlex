# SwarmFlex v0.4.0: genuine OpenDT-bundled OpenDC integration

**Status:** Executed and audited on 2026-11-21 in the isolated Python 3.13 / Java 21 environment. This document describes **real OpenDC executions using synthetic jobs**. It does not describe actual data-center meter measurements, RTDS/HIL results, or a running OpenDT Kafka service.

## Executive findings

- Implemented `OpenDTBundledAdapter`, a simulator-neutral `DatacenterSimulator` and optional `WindowFlexibilitySimulator` implementation that invokes the user's **actual bundled OpenDCExperimentRunner** from `opendt-master.zip`. The runner generated real Parquet outputs for each scenario.
- Built a Java Parquet I/O helper compiled against the 80 library JARs included with OpenDT, avoiding dependence on Python `pyarrow`. All resource conversion, subprocess invocation, output checks, and content-based caching remain inside the adapter.
- Executed an end-to-end federation with two independent private workloads (DC A and DC B), each locally confirming interval flexibility before committing to a power-domain request. There is **no global queue**, and the federation transport carries only offers, reservations, and activation responses.
- Ran a 12-scenario power sensitivity study (six schedules per site, including the no-deferral baseline) **plus five real OpenDC heterogeneous CPU-intensity scenarios**, and three additional real-executable integration tests within the automated suite. The sample-level results are independently checked by `scripts/verify_real_results.py`.

## Upstream provenance

The simulator executable and all its dependencies came from the user's attached `opendt-master.zip`. The Java program's exact binary and classpath are fingerprinted in `results/PROVENANCE.json`. The ZIP itself is **not redistributed** with SwarmFlex. The executable is the historical `OpenDCExperimentRunner` (CLI `--experiment-path`), **not** the OpenDC 3 source project from the separate archive. Running OpenDT's whole Kafka/FastAPI/Grafana stack is not part of this test.

## Integration boundary

```text
SwarmFlex federation & commitments  (no OpenDT imports)
    |
    v
DC SiteAgent + private local jobs    (no global queue)
    |
    v
DatacenterSimulator                [stable, required]
WindowFlexibilitySimulator         [optional, interval verification]
    |
    v
OpenDTBundledAdapter               [replaceable, site-local]
    |----> Java Parquet input generator (compiles from project/java/)
    |----> actual bundled OpenDCExperimentRunner
    `----> real powerSource.parquet + task.parquet

Independent PowerBackend, SupervisoryGateway --> future RTDS bridge
```

Core interfaces: `src/swarmflex/ports.py`. Adapter: `src/swarmflex/adapters/opendt_bundled.py`. Local interval decision policy: `MeasuredFlexSiteAgent` in `local.py`. The domain-independent federation is unchanged (`federation.py`). The adapter never publishes private jobs across sites. It runs independent **offline what-if** scenarios; it neither controls a running OpenDT instance nor manages live Kubernetes/Slurm processes.

The adapter's deterministic scenario hash includes job identities and start times, CPU profiles, topology content, imported carbon trace, local simulation clock, scheduler, runner binary, helper source, and dependency JARs. It writes attempts into isolated directories and only installs a verified cache record once a completed Parquet result has been parsed. A repeated, unchanged scenario produces the same sampled numerical power trace; changing a future job's start produces a different trace.

## Workload construction and justification

The goal is an **interpretable, small-HPC-scale validation** of coordination and workload-shifting physics, not a production data-center forecast. The OpenDT distribution's SURF example topology supplies the CPU/IT-power model. We change host counts to create two independently sized sites and synthesize private compute jobs, all using its supported task/fragment schemas. This avoids the original SURF dataset's string-ID incompatibility with the bundled runner and makes baselines and counterfactuals exactly comparable.

| Parameter | DC A | DC B | Why |
|:--|--:|--:|:--|
| Servers | 150 | 120 | Independent site sizes; enough capacity for the jobs below, without intentional overload |
| Fixed/essential jobs | 50 | 35 | Load that cannot be deferred in response to grid requests |
| Deferrable batch jobs | 85 | 75 | Flexible but non-preempted 16-core jobs with 30-minute admission slack |
| Per-job CPU cores | 16 | 16 | Fits one server in the supplied 16-core model; avoids impossible multi-server placement for one task |
| CPU capacity per core | 2,100 MHz | 2,100 MHz | Supplied SURF topology value |
| CPU demand per core | 1,900 MHz | 1,900 MHz | ~90.5% busy when running; compute-intensive batch-work assumption |
| Memory per job | 16,000 MB | 16,000 MB | Conservative cluster memory requirement within supplied host capacity |
| Flexible run length | 60 min | 60 min | Large enough to defer by 30 minutes without preempting jobs |
| Flexible original start | 30 min | 30 min | Common modeled response time, simplifying causal comparisons |
| Flexible deferred start | 60 min | 60 min | 30-minute deferral; within allowable latest start of 70 min |
| Total observation horizon | 150 min | 150 min | Captures the whole delayed run and return to baseline |

Fixed job arrivals occur at simulation minutes 0, 10, and 20; their execution continues until the end of the observation period. All 85/75 flexible jobs arrive at minute 30. This controlled homogeneous job shape is deliberate: it makes any variation in predicted site demand attributable to **how many jobs are postponed**, not to random job-size effects. It also explains why the two sensitivity curves have nearly the same per-job slope: the same CPU power model and compute profile were used at both sites.

**Model realism limitation:** These are synthetic job traces and the supplied example CPU power parameters, which must be recalibrated against site-level IT meter data before interpreting absolute kW magnitudes. The generated trace excludes cooling, pumps, UPS losses, PUE, geographically distinct grid nodes, network delay, hardware power limits under transients, and site/organization-specific workload policy. We deliberately do not multiply the results into MW without evidence.

## Grid request, federation protocol, and acceptance threshold

- The power agent requests **2.0 kW** from minutes 30–60, with agreement by minute 20; each site has a separate local decision and reservation journal.
- The local agent tests deferring its entire eligible batch set from minute 30 to 60. It extracts baseline and modified **actual OpenDC** IT-power traces.
- The source simulator exports every **150 simulated seconds**. Site capacity is calculated from the **minimum** baseline-minus-modified difference across the 12 sampled points associated with the request window. This is a discrete-sample conservative estimate, **not** a continuous-time protection guarantee.
- Offers use an explicit 0.03 kW numerical margin before rounding down to the existing integer-kW federation message. This is a reproducibility/quantization margin, **not** a probabilistic uncertainty bound or calibrated safety certificate.
- DC A's sampled capacity is 1.4322216 kW; DC B's is 1.2637251 kW. Each advertises 1 kW, so the federation reserves 2 kW. Committing the indivisible whole-batch deferrals actually results in 2.6959467 kW of sampled power reduction; **overdelivery** is caused by conservative quantization and the batch granularity, not superior optimization.
- In an injected loss of DC B's reservation response, the request is rejected and DC A's earlier reservation is released. This is a modeled communication failure, not a WAN/SwarmAgents gRPC or Byzantine-attack demonstration.

## Observed results (all from OpenDC output, except federation protocol counts)

| Metric | Result |
|:--|--:|
| Requested reduction | 2.0000 kW |
| Conservative committed capacity | 2.0000 kW |
| Minimum sampled aggregate reduction | **2.6959467 kW** |
| Site A minimum sampled reduction | 1.4322216 kW |
| Site B minimum sampled reduction | 1.2637251 kW |
| Samples inside the 30-minute delivery window | 12 |
| Shifted modeled IT energy during delivery | 1.34797333 kWh |
| Extra modeled IT energy later in the horizon | 1.34797333 kWh |
| Federation messages for successful request | 8 (two per phase) |
| Injected reservation failure | Request declined, one earlier reservation released |
| Distinct real OpenDC cases in parameter study | 12 |
| Real OpenDC samples audited in the study | 720 |
| Automated tests, including real-executable tests | 52 passed |
| Additional real OpenDC heterogeneous CPU-intensity scenarios | 5 |

The 2.696 kW value is ~24.8% of the aggregate baseline at minute 32.5 (10.8782 kW), **for this synthetic IT-only model**. Because energy later rebounds by approximately the amount postponed, this strategy is better described as *load shifting* than *energy saving*. The energy figures are obtained independently from the native OpenDC **`energy_usage` Joules output**, converted to kWh. They agree with the corresponding 150-second power-difference accounting for the delivery and rebound intervals. OpenDC event boundaries and 150-second sampling still limit continuous-time interpretation. Terminal stop-event power records are excluded from derived power-integration checks.

## Plots

![Aggregate modeled IT power](../plots/real_opendc/01_aggregate_power_trace.png)

**Figure 1 — Power trace:** The baseline and coordinated simulations agree before minute 30; during the flexibility window the coordinated trace is lower. At minute 60, the delayed work starts and the traces converge until the original work finishes, after which the deferred-work rebound appears.

![Sampled reduction and rebound](../plots/real_opendc/02_reduction_and_rebound.png)

**Figure 2 — Demand response and rebound:** DC A and DC B each contribute independently; the aggregate exceeds the 2 kW target during the 12 sampled evaluation points. The negative portion is the later additional load from postponed work.

![Workload sensitivity](../plots/real_opendc/03_workload_sensitivity.png)

**Figure 3 — Flexibility versus postponed job count:** Six independently evaluated schedule scenarios per site (0, 15, 30, 45, 60, and the full 85/75 jobs). Under fixed host capacity and homogeneous jobs, the response scales approximately linearly. This **does not** establish linearity for heterogeneous or saturated real data centers.

![Observed scenario runtime](../plots/real_opendc/04_scenario_runtime.png)

**Figure 4 — Workstation experiment overhead:** Observed elapsed time per real OpenDC scenario on this machine. Shows a seconds-scale what-if overhead for these modest synthetic inputs, **not** a real-time scheduling or RTDS latency guarantee. The number of jobs per site stays fixed; only their admission times change.

![Energy shift and rebound](../plots/real_opendc/05_energy_shift_and_rebound.png)

**Figure 5 — Energy accounting:** Modeled temporary reduction of 0.7161/0.6319 kWh for sites A/B respectively is balanced by corresponding later energy use. This is cross-checked against the simulator's own `energy_usage` output. No claim of net energy saving is made.

![CPU intensity sensitivity](../plots/real_opendc/06_cpu_intensity_sensitivity.png)

**Figure 6 — Heterogeneous compute:** With the same 16-core job shape, simulator-predicted reduction per deferred job increased from **5.76 W at 650 MHz per core** (~31% of nominal demand) to **11.09 W at 1,250 MHz** (~60%) and **16.85 W at 1,900 MHz** (~90%). Each point comes from a genuinely executed OpenDC candidate with the same baseline configuration and 25–30 jobs in the selected tier.

![Homogeneous versus mixed-intensity workloads](../plots/real_opendc/07_homogeneous_vs_mixed.png)

**Figure 7 — Composition effect:** Deferring all 85 jobs at DC A changes the minimum sampled reduction from **1.432 kW** in the uniformly high-CPU case to **0.927 kW** for 30 low-, 30 medium-, and 25 high-intensity jobs. Thus aggregate job count alone is not a dependable flexibility envelope.

The heterogeneous test keeps server count (150), task duration (60 minutes), CPU count (16 cores), memory, and arrival times fixed; only CPU demand intensity varies by cohort. This isolates CPU power-model sensitivity, but is still only a controlled synthetic workload, not a production job distribution.

## Test matrix and honest validation boundary

| Test domain | Executed | Interpretation |
|:--|:--|:--|
| Existing federation, retries, leases, snapshots, fault injection | Yes | Deterministic in-process transport; no real network or cryptography |
| Optional window-level simulator contract | Yes | Model-neutral; unsupported backend fails closed |
| Genuine OpenDC baseline and counterfactual runs | Yes | Java 21 runner, actual OpenDC Parquet inputs/outputs |
| Two-site federation against real simulator model | Yes | Local reservations, negotiation, activation and window comparison |
| Scenario-identity cache and corrupted-cache rejection | Yes | Input hashes and output hashes validated; no cache by task count |
| Duplicate command idempotence and stale offer rejection | Yes | Local state machine tests |
| Real OpenDC trace reproducibility (independent run roots) | Yes | Same numerical time series for same inputs |
| Sample continuity and numeric power validation | Yes | No null/NaN or missing points permitted in delivery-window evaluation |
| Failure to obtain a participant's reservation | Yes | Rejected and previous reservation released |
| Actual SwarmAgents process-to-process gRPC deployment | **No** | Existing typed bridge still needs a live network integration and mTLS |
| Actual OpenDT Kafka / REST and complete SURF workload replay | **No** | Offline bundled runner; SURF strings-to-integer normalization out of scope |
| RTDS hardware, water hydraulics, subsecond grid transient validation | **No** | Future independent adapters/HIL campaign |
| Site-specific calibrated power uncertainty and confidence certificates | **No** | Required before claims about physically guaranteed flexibility |

Run `SWARMFLEX_OPENDT_ROOT=/path/to/opendt-master PYTHONPATH=src pytest -q` for the full suite. The three real executable tests are skipped when the upstream runner is unavailable; all other tests are simulator-independent or run with test doubles. Run the independent evidence auditor with `python scripts/verify_real_results.py --run results/two_dc_energy_audited`.

## Reproducibility

Unpack the user-provided `opendt-master.zip` somewhere accessible and use a **fresh output directory** for each experiment. Python 3.11+, Java 21/JDK with `javac`, and Java dependencies already bundled with OpenDT are required. No Python `pyarrow`, Docker, Kafka or internet access is needed for this offline runner path.

```bash
cd swarmflex-v0.4.0
export PYTHONPATH="$PWD/src"
export SWARMFLEX_OPENDT_ROOT=/path/to/opendt-master

python experiments/two_site_real.py \
  --opendt-root "$SWARMFLEX_OPENDT_ROOT" \
  --out results/my_fresh_study

python experiments/heterogeneous_case.py \
  --opendt-root "$SWARMFLEX_OPENDT_ROOT" \
  --out results/my_heterogeneous_study

python experiments/plot_study.py \
  --run results/my_fresh_study \
  --heterogeneous-run results/my_heterogeneous_study \
  --out plots/my_fresh_study

python scripts/verify_real_results.py \
  --run results/my_fresh_study

pytest -q
```

The included `results/two_dc_energy_audited/` has all 12 main native simulation runs, real `powerSource.parquet` and `task.parquet` files, Java runner logs, private-site scenario inputs, hashes, aggregate CSV traces, federation traces and the independent auditor result. `results/heterogeneous_site_a/` adds five additional native OpenDC experiments, including genuine Parquet output and CPU-profile sensitivity results. The output contains **synthetic input jobs** and should not be redistributed as though it were actual private DC workload data.

## RTDS and other simulator replacements

`DatacenterSimulator` is a port. The current bundled OpenDC adapter may be replaced by another DC model or a future purpose-built simulator. The federation does not import OpenDT/Java, so the deployment pattern for independent site agents remains unchanged.

The future RTDS gateway uses a different `PowerBackend`/`SupervisoryGateway` port and an externally clocked mode. RTDS must advance its electromagnetic transient simulation on its own hard real-time clock; Swarm only receives timestamped observations and issues explicitly authorized, slow supervisory requests. No distributed consensus round is placed in the electromagnetic transient loop. Existing `RTDS.md` records the time-gateway and fault-injection requirements.

## Follow-on experimental questions

1. Replace homogeneous jobs with a heterogeneous trace and calibrate the IT power model against meter observations; measure envelope error and confidence calibration.
2. Introduce per-site cooling/thermal models and coupled grid/network constraints. The DC power value must become an explicitly coupled, location-specific profile before full AQUA-FLEX claims.
3. Test adaptive batching and partial allocations to reduce excessive whole-batch overdelivery; account for deadlines, service quality and the rebound window.
4. Replace `InMemoryTransport` with authenticated SwarmAgents gRPC and quantify drop/partition/reordering effects; maintain lease and fencing safety.
5. Move the power simulation interface to RTDS gateway (initially read-only), with independent hard-real-time supervision and lab authorization.
