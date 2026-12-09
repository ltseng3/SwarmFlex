# OpenDC 3 source integration: status and reproducibility

## What was actually supplied

User-provided source archive: `opendc-master.zip`, SHA-256
`33cea424ce03be94075bffd73a892c8cbf4ce1a34776ffd9d5a597f128e62b73`.
The extracted archive contains ~922 OpenDC source files, Gradle 8.14.4 wrapper,
`opendc-cli`, and `opendc-sdk`. It contains **no precompiled OpenDC runtime distribution**.

### Source-verified interfaces

- `opendc-cli/src/main/kotlin/org/opendc/cli/Main.kt` rejects `--experiment-path`
  and uses `opendc run <experiment.json>` (optionally `--strict`).
- `opendc-cli/README.md` documents `./gradlew :opendc-cli:distTar`,
  `opendc --strict run experiment.json -o output --no-progress --no-summary`,
  and the inline SDK experiment JSON format.
- `opendc-sdk/opendc-sdk-model/src/main/kotlin/org/opendc/sdk/model/workload/TaskSpec.kt`
  defines `submissionTime`/`duration` (milliseconds), `cpuCoreCount`, `cpuCapacity`
  (MHz), `memory` (MiB), and execution fragments.
- `opendc-sdk/opendc-sdk-runner/src/main/kotlin/org/opendc/sdk/runner/telemetry/sink/ParquetSink.kt`
  defines `<output>/<experiment>/raw-output/<scenarioId>/seed=<seed>/powerSource.parquet`.
- `opendc-sdk/opendc-sdk-runner/src/main/kotlin/org/opendc/sdk/runner/telemetry/parquet/DfltPowerSourceExportColumns.kt`
  defines `timestamp` (ms), `power_source_id`, and `power_draw` (W).

This is a **different integration** from OpenDT's older OpenDCExperimentRunner.
The OpenDT adapter still exists; new code lives only in `swarmflex/adapters/opendc3.py`.

## What succeeded here

1. Safely extracted and inspected the supplied source ZIP.
2. Attempted `sh gradlew :opendc-cli:distTar --offline --no-daemon` from that source.
   Wrapper attempted to download Gradle 8.14.4 and stopped with
   `java.net.UnknownHostException: services.gradle.org`.
3. Produced four local SDK-format JSON experiments:
   - DC A baseline and deferred jobs.
   - DC B baseline and deferred jobs.
   Each uses an independent site topology. The jobs are private and are not
   transmitted into SwarmFlex federation messages.
4. Ran the adapter's isolated CLI-call contract, caching, causality,
   output-validation, and failure-path regression tests.

**What did NOT succeed:** Building OpenDC or running a real JVM/OpenDC simulation
and obtaining its genuine `powerSource.parquet` results. The test suite uses an
explicit fake process runner and reader for contract tests; its outputs are not
OpenDC simulations. No measured MW/kW reductions are claimed from OpenDC.

## How to reproduce on a machine with internet access

Requirements: Java 21, an internet connection for Gradle/Maven dependencies,
Python >=3.11, pandas and pyarrow.

```bash
# From the extracted SwarmFlex v0.3.0 directory:
python -m pip install -e '.[opendc3,dev]'
bash scripts/bootstrap_opendc3.sh /path/to/opendc-master.zip
python scripts/run_two_dc_opendc3.py --preflight
python scripts/run_two_dc_opendc3.py --prepare-only
python scripts/run_two_dc_opendc3.py
```

`bootstrap_opendc3.sh` safely unpacks the ZIP into `vendor/opendc3`, builds the
actual `:opendc-cli:distTar` distribution, unpacks it into the expected runner
path, and checks the built CLI.

The execution script writes a success manifest **only after four real CLI
invocations produce their own powerSource.parquet outputs**. It preserves
per-site, per-scenario experiment inputs, process logs, Parquet samples, and
sha256 evidence. Failures or missing dependencies are reported explicitly.

## Boundaries and known limitations

- `DatacenterSimulator` remains the only interface consumed by the federation.
- New OpenDC3 integration handles only *counterfactual admission/deferral*;
  it does not implement live task migration, checkpointing, or actual job control.
- Forecast evaluation measures power 300 simulated seconds after the decision
  boundary, to avoid comparing jobs only at the exact admission instant.
- Experiment replay assumes a private anchor task begins at `t=0`, so timestamps
  remain relative and unambiguous.
- Output sampling is conservative: a single latest timestamp no older than
  90 seconds is used, and all distinct power sources at that timestamp are summed.
- Physical/electrical network validation, RTDS integration, and real-world
  SLA enforcement remain separate layers.
- SDK JSON compatibility is inferred by inspecting the exact source and its
  example schema; **the OpenDC binary has not validated the emitted files yet**.
- The numerical power precision and meaningful load deferral benefit must be
  demonstrated only after successfully executing the native runner.
