"""Independent audit of SwarmFlex's already-produced real OpenDC experiment.

Unlike the simulation driver, this script does not have access to site-local
job information in the federation layer and never invents missing observations.
"""
from __future__ import annotations

import argparse
import csv
import hashlib
import json
import math
from collections import defaultdict
from pathlib import Path


def digest(p:Path):return hashlib.sha256(p.read_bytes()).hexdigest()


def verify(root:Path)->dict:
    root=root.resolve()
    report=json.loads((root/'experiment_report.json').read_text())
    assert report['backend']=='actual OpenDT bundled OpenDC runner'
    sites=report['runs'];assert set(sites)=={'dc-a','dc-b'}
    manifest_files=sorted((root/'simulator/sites').glob('*/*/manifest.json'))
    if len(manifest_files)<4:raise AssertionError('missing actual simulator scenario artifacts')
    samples_checked=0
    inputs=set()
    for path in manifest_files:
        m=json.loads(path.read_text())
        assert m['run_kind']=='actual_java_opendc'
        assert m['sample_count']>=24 and m['task_count']>0
        assert digest(path.parent/'power.csv')==m['power_csv_sha256']
        assert any((path.parent/'output').rglob('powerSource.parquet'))
        assert any((path.parent/'output').rglob('task.parquet'))
        assert (path.parent/'runner.log').is_file()
        with (path.parent/'power.csv').open(newline='') as f:
            power=list(csv.DictReader(f))
        assert len(power)==m['sample_count']
        for r in power:
            assert math.isfinite(float(r['power_kw'])) and float(r['power_kw'])>=0
            assert math.isfinite(float(r['energy_kwh_in_sample']))
        assert m['input_sha256'] not in inputs  # unique scenario identity
        inputs.add(m['input_sha256'])
        samples_checked+=len(power)
    for site,data in sites.items():
        for k in ('baseline_run','candidate_run'):
            assert not Path(data[k]).is_absolute(), 'evidence paths must be portable'
            assert (root/data[k]).exists(), (site,k)
        for k,pathkey in [('baseline_power_sha256','baseline_run'),('candidate_power_sha256','candidate_run')]:
            assert data[k]==json.loads(((root/data[pathkey])/'manifest.json').read_text())['power_sha256']
    trace=list(csv.DictReader((root/'power_trace.csv').open()))
    by_time=defaultdict(list)
    for r in trace:
        vals=[float(r[k]) for k in ('baseline_kw','coordinated_kw','reduction_kw')]
        assert all(math.isfinite(v) for v in vals)
        assert abs(vals[0]-vals[1]-vals[2])<1e-7
        assert abs(float(r['baseline_energy_kwh'])-float(r['coordinated_energy_kwh'])-
                   float(r['energy_shift_kwh']))<1e-8
        by_time[int(r['time_s'])].append(r)
    assert all(len(v)==2 for v in by_time.values())
    times=sorted(by_time)
    assert len(times)>=48
    start,end=report['assumptions']['window_s']
    relevant=range(start+150,end+150,150)
    delivered=[]
    for t in relevant:
        assert t in by_time
        delivered.append(sum(float(x['reduction_kw']) for x in by_time[t]))
    conservative=min(delivered)
    assert conservative>=report['metrics']['requested_kw']-1e-7
    assert abs(conservative-report['metrics']['minimum_sampled_total_kw'])<1e-7
    direct_energy=sum(float(r['energy_shift_kwh']) for t in relevant for r in by_time[t])
    assert abs(direct_energy-report['metrics']['delivered_energy_kwh'])<1e-7
    # State-contingent control must not change anything before its activation window.
    assert all(abs(float(r['reduction_kw']))<1e-6 for t in times if t<=start for r in by_time[t])
    # Energy is shifted, not destroyed; compare only non-terminal samples to avoid OpenDC stop event.
    total_shift=report['metrics']['delivered_energy_kwh']
    rebound=sum(item['rebound_energy_kwh'] for item in report['metrics']['site_data'].values())
    assert abs(total_shift-rebound)<0.001
    assert all(abs(float(r['reduction_kw']))<1e-6
               for t in times if 7200<=t<9000 for r in by_time[t])
    assert report['scenarios']['normal']['accepted']
    assert not report['scenarios']['reservation_failure']['accepted']
    assert report['scenarios']['reservation_failure']['messages']['flex.release']>=1
    messages=json.loads((root/'federation_trace.json').read_text())
    assert not any('batch' in str(m) or 'critical' in str(m) or 'job_id' in str(m)
                   for m in messages)
    return {'passed':True,'real_scenario_count':len(manifest_files),
            'power_rows_audited':samples_checked,'federation_messages':len(messages),
            'delivery_window_sample_count':len(delivered),
            'minimum_aggregate_kw':conservative,
            'energy_shifted_kwh':total_shift,'energy_rebound_kwh':rebound,
            'no_cross_site_job_data_in_federation_messages':True}


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--run',type=Path,required=True)
    args=parser.parse_args()
    result=verify(args.run)
    dest=args.run/'verification_report.json'
    dest.write_text(json.dumps(result,indent=2))
    print(json.dumps(result,indent=2))

if __name__=='__main__':main()
