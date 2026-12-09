"""Rerun the matched controls, verification suite and three-process experiment."""
import argparse
import os
from pathlib import Path
import shutil
import subprocess
import sys

ROOT = Path(__file__).resolve().parent

def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("destination", type=Path, help="New empty directory for results")
    args = parser.parse_args()
    destination = args.destination.resolve()
    if destination.exists() and any(destination.iterdir()):
        parser.error("choose a new or empty destination")
    binary = os.environ.get("REDIS_SERVER") or shutil.which("redis-server")
    if not binary or not Path(binary).is_file():
        parser.error("install redis-server or set REDIS_SERVER to its executable path")
    env = os.environ.copy()
    env.update(REDIS_SERVER=str(Path(binary).resolve()), PYTHONDONTWRITEBYTECODE="1",
               PYTHONPATH=os.pathsep.join(str(ROOT.parent/v) for v in ['src','experiments']))
    destination.mkdir(parents=True, exist_ok=True)
    controls = destination/'controls'
    baseline = controls/'baseline'
    threaded = controls/'threaded'
    sim = destination/'sim'
    (baseline/'data').mkdir(parents=True)
    threaded.mkdir()
    sim.mkdir()
    for site, filename in [(baseline,'experiment.py'), (baseline,'overlap.py'),
                           (threaded,'experiment.py'), (threaded,'compare.py')]:
        shutil.copy2(ROOT/'controls'/site.name/filename, site/filename)
    shutil.copy2(ROOT/'controls'/'audit.py', controls/'audit.py')

    def run(*command, stream=None):
        subprocess.run([sys.executable, *map(str,command)], stdout=stream,
                       stderr=subprocess.STDOUT if stream else None, check=True, env=env)

    with (controls/'swarmflex-tests.txt').open('w') as stream:
        run('-m','pytest','-rs','-p','no:cacheprovider',ROOT.parent/'tests',stream=stream)
    run(baseline/'experiment.py')
    run(baseline/'overlap.py')
    run(threaded/'compare.py')
    run(controls/'audit.py')
    with (sim/'run.log').open('w') as stream:
        run(ROOT/'simhosts'/'runner.py','--pairs',60,'--warmups',3,'--seed',252,
            '--rtt-ms',4,'--output',sim,stream=stream)
    run(ROOT/'simhosts'/'analyze.py',sim)
    run(ROOT/'simhosts'/'audit.py',sim)
    print(f'Results and audits written to {destination}')

if __name__=='__main__':
    main()
