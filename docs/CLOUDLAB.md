# CloudLab runbook

Reserve an Ubuntu 24.04 LTS node with SSH access and enough free disk for Java
simulator outputs. The commands below assume a single Linux node and virtual
simulation time. They do not require a multi-node CloudLab profile or any
public network listener. Install Python, Git, Java 21 (for native OpenDC) and
Redis (only for the transport benchmark):

```sh
sudo apt-get update
sudo apt-get install -y git python3 python3-venv openjdk-21-jdk redis-server
python3 --version
java -version
javac -version
redis-server --version
```

Obtain the repository (or unpack the source bundle if the initial Git push has
not been done), then run from its root:

```sh
git clone https://github.com/ltseng3/SwarmFlex.git
cd SwarmFlex
python3 -m venv .venv
source .venv/bin/activate
python -m pip install --upgrade pip
python -m pip install -e '.[dev,plots]'
python -m pytest -rs
mkdir -p runs
swarmflex-demo --scenario normal --output runs/toy-normal.json
swarmflex-demo --scenario activation_loss --output runs/toy-activation-loss.json
```

Without OpenDT, the three native runner tests will be skipped. The normal toy
scenario should request 1150 kW and confirm/model 1300 kW; the loss case must
report the unreachable site's status as unknown. These values are synthetic,
not physical power readings. No hardware or live workload is touched.

## Java/OpenDC stage

Copy/extract the exact OpenDT ZIP used by the student to a local directory (or
try `bash scripts/bootstrap_opendt.sh`, which checks out upstream pin
`21da08cc20fdbc391780b0800bf83fdfb2695e90`). The supplied ZIP is the best match
for the archived experiment; the pin's binary compatibility was not tested
in this review. Ensure the executable and Java libs exist:

```sh
export SWARMFLEX_OPENDT_ROOT="$HOME/opendt-master"
RUNNER="$SWARMFLEX_OPENDT_ROOT/opendc/bin/OpenDCExperimentRunner/bin/OpenDCExperimentRunner"
test -f "$RUNNER"
chmod +x "$RUNNER"
test -d "$SWARMFLEX_OPENDT_ROOT/opendc/bin/OpenDCExperimentRunner/lib"
test -f "$SWARMFLEX_OPENDT_ROOT/workload/SURF/carbon_zones/NL.parquet"
python -m pytest tests/test_bundled_opendc.py -rs
python experiments/three_site_federation_real.py \
  --opendt-root "$SWARMFLEX_OPENDT_ROOT" --out runs/native-three-site-001
```

Check that the three native tests **run**, rather than skip. Inspect new
`task_lifecycle.csv`, manifests, power CSV and Parquet in `runs/` locally. A
missing deadline certificate or mismatched horizon should reject an offer;
do not weaken validation to make a run pass. Native task state and scheduling
are simulated, not actual hardware telemetry.

## Transport stage

```sh
python -m pip install -r benchmark/requirements.txt
python benchmark/simhosts/runner.py --pairs 2 --warmups 0 --seed 252 --output runs/transport-smoke
python benchmark/simhosts/analyze.py runs/transport-smoke
python benchmark/simhosts/audit.py runs/transport-smoke
python benchmark/reproduce.py runs/transport-full
```

A local temporary Redis server and three processes are used; this is not a
physical multi-host WAN benchmark. Keep Redis on loopback; the SwarmAgents
bridge is not a secure WAN deployment. Never expose the prototype's transport
ports to the public network. For comparison with previous data use the original
v0.5 archive. Record `git rev-parse HEAD`, `python --version`, Java version,
runner hashes, and machine profile for each new experiment.

## Shared development

Use a branch for each student change, run tests, and open a pull request. Keep
`runs/`, `.venv/`, local SQLite state, downloaded upstream binaries and private
workload traces out of Git. Save original research evidence separately. Do not
reuse v0.5 journals or mix wire schema versions.
