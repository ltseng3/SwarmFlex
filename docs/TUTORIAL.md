# SwarmFlex hands-on tutorial (v0.6)

This tutorial takes a new contributor from a deterministic local simulation to
offline OpenDC evaluation and transport benchmarking. No live grid or data
center is controlled. Run everything from the repository root unless noted.

## 1. Install and verify

On CloudLab, reserve one Ubuntu 24.04 node and SSH into it. On a local Linux
machine, use the same commands. Python 3.11+ is required.

```sh
sudo apt-get update
sudo apt-get install -y git python3 python3-venv
git clone https://github.com/ltseng3/SwarmFlex.git
cd SwarmFlex
python3 -m venv .venv
source .venv/bin/activate
python -m pip install --upgrade pip
python -m pip install -e '.[dev]'
python -m pytest -rs
mkdir -p runs
git rev-parse HEAD
```

The v0.6 release review recorded 88 passing tests and three native-runner
tests skipped when OpenDT was absent. Check the actual output for your
checkout rather than treating this count as permanent. If you already have a
checkout, update it with `git pull --ff-only` on a clean main branch. Do not
reuse journals from schema v1.

## 2. Run the four reference scenarios

```sh
for scenario in normal partition recover activation_loss; do
    swarmflex-demo --scenario "$scenario" --output "runs/toy-$scenario.json"
done
```

The normal request asks for 1,150 kW starting at logical second 600 for 300
seconds, with a response deadline of second 300. Each site chooses whole jobs;
it can reserve more than the requested amount. These intentionally large
synthetic powers exercise the protocol, not OpenDC or a calibrated facility.

| Scenario | Accepted plan? | Reserved kW | Confirmed activation kW | Modeled reduction at start kW |
|---|---|---:|---:|---:|
| normal | yes | 1300 | 1300 | 1300 |
| partition | no | 0 | n/a | 0 |
| recover | yes | 1450 | 1450 | 1450 |
| activation_loss | yes | 1300 | 800 | 800 |

In partition, a reserve call to dc-b fails and there is no backup. In recover,
dc-c is available as an alternative. In activation_loss, dc-b becomes
unreachable before activation; its status is unknown to the coordinator.
The toy harness knows its own modeled schedule, but a real coordinator would
not be entitled to infer physical delivery from a missing acknowledgment.

Inspect the generated reports without any plotting dependency:

```sh
python - <<'PY'
import json
from pathlib import Path
for p in sorted(Path("runs").glob("toy-*.json")):
    d = json.loads(p.read_text())
    a = d["activation"] or {}
    print(d["scenario"], d["accepted"], d["reserved_kw"],
          a.get("confirmed_activation_kw"), a.get("unknown_sites"),
          d["actual_reduction_kw"])
PY
```

Read `commitments`, `message_counts`, `transport_trace` and
`per_site_events` as well. The trace intentionally logs envelope metadata,
not raw workload payloads. A toy power difference at a single timestamp is
not an independent whole-window physical measurement.

## 3. Build a minimal site and see the rebound

Save the following as `runs/first_site.py`. The local job definitions are
private to the site; the coordinator receives offers and acknowledgments.
The script retains the original list only as an experiment observer.

```python
from swarmflex.clock import VirtualClock
from swarmflex.contracts import FlexRequest
from swarmflex.federation import FederationCoordinator
from swarmflex.journal import SiteJournal
from swarmflex.local import SiteAgent
from swarmflex.ports import LocalJob
from swarmflex.transport import InMemoryTransport
from swarmflex.adapters.toy_dc import ToyDatacenterSimulator

clock = VirtualClock()
bus = InMemoryTransport()
twin = ToyDatacenterSimulator(idle_kw=0.5)
journal = SiteJournal()  # ephemeral in-memory SQLite
jobs = [
    LocalJob("batch", 60, 60, 1.25, 120),
    LocalJob("critical", 0, 240, 0.75, 0, movable=False),
]
site = SiteAgent(site_id="dc-lab", grid_node="feeder-lab",
                 jobs=jobs, twin=twin, clock=clock,
                 unit_cost=1, journal=journal)
bus.register(site.site_id, site)
coord = FederationCoordinator(bus, clock)
req = FlexRequest("lab-1", "feeder-lab", 1.0, 60, 60, 30)
plan = coord.negotiate(req, (site.site_id,))
assert plan.accepted
clock.advance_to(req.start_s)
activation = coord.activate(plan)
print("Confirmed kW:", activation.confirmed_activation_kw)

print("time_s baseline_kw candidate_kw delta_kw")
for t in (0, 60, 120, 180):
    before = twin.observe(site.site_id, t, jobs).power_kw
    after = twin.observe(site.site_id, t, site.private_jobs()).power_kw
    print(t, before, after, before - after)
journal.close()
```

```sh
python runs/first_site.py
```

Expected output:

```text
Confirmed kW: 1.25
time_s baseline_kw candidate_kw delta_kw
0 1.25 1.25 0.0
60 2.5 1.25 1.25
120 1.25 2.5 -1.25
180 1.25 1.25 0.0
```

The batch job originally runs over [60,120); activation moves it to
[120,180). The critical job and idle power are unchanged. The 1.0 kW request
is fulfilled by a whole 1.25 kW job. Over either 60-second interval,
the shifted energy is 1.25 * 60 / 3600 = 0.020833 kWh. Positive delta
means reduction, negative delta means rebound. This rectangular toy model
does not include cooling or hardware dynamics.

Try changing the request to 1.251 kW: negotiation should reject it. Restore
1.0 kW and change the batch job's latest start to 90: there is no feasible
60-second postponement. Use a fresh clock, agents and request IDs per trial.
Do not change the clock to a wall-clock timestamp or try mid-run preemption.

## 4. Use the native OpenDT-bundled OpenDC runner

The external Java distribution is **not bundled** with SwarmFlex. Obtain the
exact distribution used in the original student experiments. See
[CloudLab setup](CLOUDLAB.md) for the optional pinned bootstrap, filesystem
checks and runner path. Compatibility of that alternative distribution and
fresh native runs has not been established by the v0.6 review.

```sh
sudo apt-get install -y openjdk-21-jdk
python -m pip install -e '.[dev,opendt,plots]'
export SWARMFLEX_OPENDT_ROOT="$HOME/opendt-master"
python -m pytest tests/test_bundled_opendc.py -rs
python experiments/three_site_federation_real.py \
  --opendt-root "$SWARMFLEX_OPENDT_ROOT" --out runs/native-three-site-001
```

The integration tests must execute and pass, not skip. If the runner,
classpath, topology or native workload assets are missing, resolve that
dependency before interpreting results. Use a new output directory each time.

The three-site experiment has two predefined cases: a 3 kW target across
three modeled sites, and a 2 kW target with site A unreachable. The experiment
uses actual Java OpenDC workload replay but in-memory federation messaging.
It checks the sampled minimum reduction independently of activation
confirmation and writes `real_three_site_federation.json`.

Inspect:

- `request_kw`, `reserved_kw`, `confirmed_activation_kw` and
  `sampled_aggregate_kw` in that JSON;
- per-site minimum sampled reductions, selected sites and message counts;
- the native simulator's baseline/candidate power traces, lifecycle CSV,
  manifests, and private site journals under the output directory.

The model uses 150-second intervals and requires common trace coverage through
task completion. Failed or late tasks, missing lifecycle evidence, or
incompatible sample horizons should reject a flexibility offer. The 30 W
model margin is an existing research assumption, not a calibrated guarantee.
The native report is modeled IT power; it is not an electrical meter reading.
Never replace missing samples with zero or weaken the deadline validator to
get a passing result.

## 5. Benchmark communication separately

Only after the toy tests pass, install Redis and the benchmark dependencies.
This remains a single-host, loopback, multi-process study.

```sh
sudo apt-get install -y redis-server
python -m pip install -r benchmark/requirements.txt
python benchmark/simhosts/runner.py --pairs 2 --warmups 0 --seed 252 --output runs/transport-smoke
python benchmark/simhosts/analyze.py runs/transport-smoke
python benchmark/simhosts/audit.py runs/transport-smoke
```

Use [benchmark instructions](../benchmark/README.md) for the full experiment.
The smoke run checks the workflow; two pairs are not enough for meaningful
latency inference. These results do not measure OpenDC forecast runtime or a
physical WAN deployment. Fresh Redis benchmarking was not verified during the
v0.6 review.

## 6. Debugging and research hygiene

| Symptom | First check |
|---|---|
| Import errors | Activate the venv, install editable package, run from repo root. |
| Native tests skipped | Check the runner root and the skip reason from pytest -rs. |
| No feasible offer | Check grid node, response deadline, job starts, latest starts, completion deadline and existing commitments. |
| Confirmation lower than reservation | Inspect failed/unknown sites; reconcile status rather than assuming delivery. |
| Missing/invalid native evidence | Check simulator logs and lifecycle/interval coverage; keep failed run artifacts locally. |
| Old journal rejected | Use a new schema-v2 journal and output directory. |

For each experiment save the git SHA, command, seed if applicable, Python and
Java versions, runner identity, CloudLab node profile, and raw output. Keep
private workloads and journals out of the public repository. Retain the
original archive separately and label old v0.5 results as such.

For shared development, create a branch, make a small change, add regression
tests and open a pull request. Read [architecture design](ARCHITECTURE.md) for
the protocol and extension boundaries and [Milestone 1](MILESTONE1.md) for
the correctness decisions.

The four toy scenario outputs and the minimal-site example above were
checked against the v0.6 source bundle. The native and Redis steps are
documented workflows, not newly executed CloudLab experiments.

## 7. Power-audience progress figures

From the repository root, with the virtual environment activated:

```sh
python -m pip install -e '.[plots]'
python experiments/coordination_mechanisms.py --out runs/coordination-001 --trials 1000
python experiments/coordination_water_toy.py --out runs/coordination-001
python experiments/swarmflex_progress_plots.py --run runs/coordination-001
```

The plotting script writes four PNG (300 DPI) and vector PDF figure pairs
plus `cross_domain_faults.csv` under
`runs/coordination-001/power_audience_plots/`. The figures cover adaptive
allocation under faults, local operating restrictions, water storage, and
cross-domain contingency response. These are policy-level experiments using
archived OpenDC-derived offers and an analytical pump, not new native OpenDC
runs or hydraulic-network simulations. Outages are known before allocation.

To download the figures, run this from your laptop's local terminal,
replacing CLOUDLAB_HOST with the hostname used for SSH:

```sh
scp -r USER@CLOUDLAB_HOST:~/SwarmFlex/runs/coordination-001/power_audience_plots .
```
