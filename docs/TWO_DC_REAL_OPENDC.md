# Real OpenDC two-site execution protocol

## Purpose

This experiment requests **four genuine OpenDC subprocess simulations** via upstream OpenDT's `odt_common.odc_runner.OpenDCRunner`: a baseline and a candidate local deferral schedule for each of **two autonomous data centers with different private workloads**.

It measures simulated site power at a common 600-second decision boundary. It does not emulate a cross-DC shared job queue, migrate running workloads, or validate real operating constraints. Both sites deliberately use the same upstream SURF hardware topology for a controlled workload comparison; each has its own isolated workload traces and simulation output directory. Replace the topology path for one site if hardware heterogeneity is needed.

## Upstream revision and environment

OpenDT source is pinned to `21da08cc20fdbc391780b0800bf83fdfb2695e90` (master, October 31, 2026), with its bundled OpenDCExperimentRunner. The runner is a real Java process, not a Python power-model replacement.

Requires outbound GitHub access for the bootstrap; Python >=3.11, Java 21, and the `pyarrow` Python package. The full OpenDT Docker services are **not required** because the script invokes its native OpenDCRunner directly.

From the root of the extracted archive:

```bash
bash scripts/bootstrap_opendt.sh
python scripts/run_two_dc_opendc.py --preflight
python scripts/run_two_dc_opendc.py
```

The `--preflight` option has a nonzero exit status when any required dependency is missing. It never creates simulated power outputs.

When the complete real run succeeds, it creates a **new uniquely named run directory** under `runs/two-dc-opendc/` containing `real_opendc_results.json`, two site directories, and four content-addressed scenario directories. Each scenario directory contains:

- `input/topology.json`
- `input/experiment.json`
- `input/now/tasks.parquet`
- `input/now/fragments.parquet`
- `output/now/powerSource.parquet`
- `metadata.json`
- `swarmflex_forecast.json`

The experiment report records power-source SHA-256 hashes, file sizes, private job counts, elapsed subprocess evaluation times, baseline/candidate kW, and the combined change. `status: REAL_OPENDC_EXECUTED` is written only **after** the script validates all four native runner artifacts. On a failed attempt, the script creates `FAILED.json` instead and returns a nonzero exit code.

The power change is an **estimate** from OpenDC, not an empirically delivered reduction; it may be zero or negative. No numerical power outcome is assumed. The runtime needs calibration against actual DC telemetry before physical claims.

## Private workloads

Two separate JSON files model locally owned workloads:

- `examples/two_dc_site_a.json`: sustained essential compute plus two deferrable batch jobs.
- `examples/two_dc_site_b.json`: interactive compute, nondeferrable analytics, and one deferrable research workload.

The two scenarios evaluate at simulated time `t=600 s`, just as the deferrable jobs would arrive. The proposed local changes postpone those jobs without altering previously begun work. The private workloads and compute profiles stay within each site's adapter invocation; the federation API exchanges only bounded flexibility offers.

## Precision and known limitations

SwarmFlex v0.2.1 retains fractional kilowatts (`DcForecast.power_kw: float`), so small but legitimate OpenDC changes are not rounded to zero. Upstream OpenDC typically exports power at 150-second intervals; observations must satisfy the adapter's freshness bound. The adapter takes the most recent available sample at or before the decision boundary.

The native OpenDT runner reconstructs simulations from the beginning of the trace and does not support arbitrary stateful, live mid-run checkpoint migration. These experiments do **counterfactual local admissions**, not dynamic reconfiguration of an already-running OpenDC process.

## Local execution record (November 21, 2026)

The 29 SwarmFlex automated tests passed. **The actual OpenDC binary was not executed here.** The pinned `git clone` failed because GitHub DNS/network access was unavailable; neither the upstream checkout nor the Arrow dependency was present. The local preflight correctly returned `ready=false`. See `examples/two-dc-preflight.json` for machine-readable details. Do not cite the controlled-runner tests as OpenDC validation.

The native experiment should be run on a networked developer host, then the resulting `real_opendc_results.json` and four `powerSource.parquet` files can be inspected and compared for scientific validation.
