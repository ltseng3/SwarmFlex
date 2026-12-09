# SwarmFlex v0.4.0

**Autonomous data-center flexibility federation with an interchangeable simulation backend.**

The study is now integrated with the **real OpenDCExperimentRunner bundled in the user-supplied OpenDT archive**. Two isolated DC sites use private job plans and real OpenDC power forecasts to negotiate a short-term demand reduction. All cross-site information is limited to local flexibility offers, reservation receipts, and activation acknowledgments—**there is no central job queue**.

[**Read the complete experiment report, assumptions, plots, and test matrix**](docs/REAL_OPENDC_INTEGRATION.md).

## Demonstrated result

| Metric | Result |
|:--|--:|
| DC sites | 2 independent private workloads |
| Modeled servers | 150 + 120 |
| Flexible batch jobs | 85 + 75 |
| Demand reduction requested | 2 kW for 30 minutes |
| Minimum sampled power reduction | **2.6959467 kW** |
| Modeled energy shifted | 1.34797333 kWh |
| Later rebound energy | 1.34797333 kWh |
| Real OpenDC study scenarios | **17** (12 primary + 5 heterogeneous) |
| Automated tests | **52 passed**, including genuine runner tests |

**Interpretation:** Results are computed from real OpenDC simulator outputs using *synthetic* workloads and the supplied SURF CPU-power curve. They are **not** live DC measurements, a full OpenDT Kafka deployment, water/power coupled simulation, or RTDS hardware results. Only the 150-second sampled reduction, not continuous physical safety, was checked.

## Architecture

```text
FederationCoordinator (versioned messages, leases, failure handling)
   |             |                    |
   v             v                    v
DC site A    DC site B          PowerBackend (RTDS later)
(private)    (private)
   |             |
   v             v
DatacenterSimulator (stable port)  +  WindowFlexibilitySimulator (optional)
   |             |
   v             v
OpenDTBundledAdapter or future DC simulator
   |        (isolated, content-addressed site-local scenario runs)
   v
Real OpenDT-bundled OpenDCExperimentRunner + native Parquet outputs
```

No OpenDT-specific Python types, Java classes, or Parquet readers are imported by `federation.py`, `ports.py`, or the local scheduler. The `WindowFlexibilitySimulator` protocol is optional; backends without interval predictions are still usable for observations but must refuse model-certified offers.

## Run the real study

Install optional test and plotting tools with `python -m pip install -e ".[dev,plots]"` in a network-enabled environment, or use the tools already available locally. The Java/OpenDC bridge itself has no Python Arrow dependency.

Requirements: Python 3.11+, JDK 21 with `javac`, and the **extracted** user-provided `opendt-master.zip` containing `opendc/bin/OpenDCExperimentRunner/`. The bundled JARs are used; **Python `pyarrow`, Docker, and network access are not required** for this study.

```bash
export PYTHONPATH="$PWD/src"
export SWARMFLEX_OPENDT_ROOT=/absolute/path/to/opendt-master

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

python scripts/verify_real_results.py --run results/my_fresh_study
SWARMFLEX_OPENDT_ROOT="$SWARMFLEX_OPENDT_ROOT" pytest -q
```

Use a *new* `--out` directory for each study to avoid resuming a site's durable reservation journal from a previous protocol execution. The simulator cache is content-addressed and isolated per site.

## Evidence included

- `results/two_dc_energy_audited/`: all 12 primary real OpenDC scenario inputs, Parquet outputs, power CSV traces, logs, SHA manifests, federation message trace, summary metrics, and audit report.
- `results/heterogeneous_site_a/`: five additional native OpenDC runs testing different CPU demand levels.
- `plots/real_opendc/`: seven exploratory figures, all created from actual exported OpenDC power samples.
- `docs/REAL_OPENDC_INTEGRATION.md`: workload design and justification, interpretation, test matrix, RTDS boundary.
- `results/PROVENANCE.json`: SHA256 of the exact user-supplied upstream ZIP, bundled executable and JAR set; Java/Python versions.
- `src/swarmflex/adapters/opendt_bundled.py`: Java-native offline adapter implementing the simulator-neutral ports.
- `java/`: Parquet converter and reader built from the already-bundled OpenDC JARs.
- `tests/`: original federation tests plus window-capability, failure-mode, native runner, and replay reproducibility checks.

## Explicit limitations and next interfaces

This integration executes **offline what-if simulations**, not dynamic action against an OpenDT service's Kafka workload stream or a production scheduler. Actual SwarmAgents gRPC deployment, distributed authentication, calibrated uncertainty, heterogeneous job traces, power/water network constraints, RTDS control, and wide-area fault campaigns are next-stage work. OpenDC 3 and RTDS use separate adapters. RTDS, when added, must be allowed to advance on its own real-time clock.

Legacy v0.1–v0.3 design and setup information is retained under `docs/`.
