# SwarmFlex 0.6 — shared research prototype

SwarmFlex coordinates a requested IT-power reduction across autonomous data
centers without transmitting their private job queues. It supports a local toy
model, an offline OpenDT-bundled OpenDC runner, and a SwarmAgents message bridge.
It is not a live grid controller or a validated production digital twin.

## Quick start (CloudLab or local Linux)

Python 3.11+ (Ubuntu 24.04 / Python 3.12 recommended):

```sh
python3 -m venv .venv
source .venv/bin/activate
python -m pip install -e '.[dev]'
python -m pytest
swarmflex-demo --scenario normal
swarmflex-demo --scenario activation_loss
```

## Documentation

- [Hands-on tutorial](docs/TUTORIAL.md) — start here; four scenarios, a minimal Python example, native OpenDC and benchmark workflows.
- [Architecture design](docs/ARCHITECTURE.md) — components, protocol sequence, state machine, data contracts, model boundaries and deployment diagrams.
- [CloudLab setup](docs/CLOUDLAB.md) — installation and experiment runbook.
- [Milestone 1 changes](docs/MILESTONE1.md) — engineering decisions and fixes.
- [Archived evidence policy](docs/ARCHIVE.md) — provenance and historical results.
- [Transport benchmarks](benchmark/README.md) — communication experiments.

## Actual OpenDC simulation (external Java 21 runner)

Use the exact OpenDT bundle supplied by the student, or attempt the pinned
upstream setup in `scripts/bootstrap_opendt.sh`. Keep upstream binaries outside
Git; no OpenDT or SwarmAgents source is vendored here. From the repository root:

```sh
export SWARMFLEX_OPENDT_ROOT=/absolute/path/to/opendt-master
python -m pytest tests/test_bundled_opendc.py -rs
python experiments/three_site_federation_real.py \
  --opendt-root "$SWARMFLEX_OPENDT_ROOT" --out runs/three-site-001
python experiments/two_site_real.py \
  --opendt-root "$SWARMFLEX_OPENDT_ROOT" --out runs/two-site-001 --no-sweep
```

Use fresh output directories. Native tests skip without the external runner;
if using OpenDC, require all three native tests to execute and pass. OpenDC
window offers require matching 150-second traces through task completion and
successful actual lifecycle evidence. Alternative point-only adapters are
experimental and do not certify deadlines or full delivery windows.

## Version and compatibility

- Wire schema **2**, SwarmAgents envelope prefix `swarmflex.v2.`; update all
  peers together. Old journals are rejected; use fresh experiment journals.
- Public kW fields retain their names with integer-watt resolution; allocation
  is calculated in watts. Activation confirmations are not power measurements.
- The toy scheduler isolates overlapping delivery/recovery intervals. The
  non-additive measured path admits at most one committed deferral per site
  per workload epoch until a future combined-schedule optimizer is implemented.
- Historical v0.5 studies remain archived, not v0.6 performance results.

Original research and implementation by the SwarmFlex prototype contributors;
see [LICENSE](LICENSE). No live RTDS actuation is implemented.
