"""Extra heterogeneous DC experiment; genuine OpenDT-bundled OpenDC results.

Private workload and topology stay site-local. No production control.
"""
from __future__ import annotations
import argparse,csv,json,io
from pathlib import Path
from swarmflex.adapters.opendt_bundled import OpenDTBundledAdapter
from swarmflex.adapters.opendt_native import ComputeProfile
from swarmflex.ports import LocalJob,ScheduleChange

START,END,HORIZON=1800,3600,9000
OPTIONS=(0,20,40,60,80,90)

def make_jobs()->list[LocalJob]:
    jobs=[]
    for n in range(25):
        s=0 if n<10 else 600 if n<18 else 1200
        jobs.append(LocalJob(f'dc-c-essential-{n:03d}',s,HORIZON-s,0,s,False))
    for n in range(90):
        jobs.append(LocalJob(f'dc-c-flex-{n:03d}',START,3600,0,4200,True))
    return jobs

def make_profiles(jobs:list[LocalJob])->dict[str,ComputeProfile]:
    profiles={}
    for j in jobs:
        if not j.movable: mhz=1250
        else:
            i=int(j.job_id.rsplit('-',1)[1]);mhz=1900 if i<40 else 1250 if i<70 else 650
        profiles[j.job_id]=ComputeProfile(cpu_count=16,cpu_capacity_mhz=2100,mem_capacity_mb=16000,cpu_usage_mhz=mhz)
    return profiles

def run(opendt:Path,project:Path,out:Path,hosts:int=120):
    out.mkdir(parents=True,exist_ok=True)
    topo=json.loads((opendt/'workload/SURF/topology.json').read_text())
    topo['clusters'][0]['hosts'][0]['count']=hosts
    config=out/'config'/'dc-c-topology.json';config.parent.mkdir(parents=True,exist_ok=True)
    config.write_text(json.dumps(topo,indent=2))
    jobs=make_jobs()
    model=OpenDTBundledAdapter(site_id='dc-c',opendt_root=opendt,topology_json=config,
        java_source=project/'java',run_root=out/'simulator',job_profiles=make_profiles(jobs),timeout_s=240)
    baseline=model.trace('dc-c',jobs)
    results=[]
    for n in OPTIONS:
        eligible=[j for j in jobs if j.movable][:n]
        window=model.evaluate_window('dc-c',START,END,jobs,ScheduleChange({j.job_id:END for j in eligible}))
        results.append({'site':'dc-c','host_count':hosts,'deferred_jobs':n,
            'minimum_sampled_kw':window.guaranteed_sampled_kw,
            'mean_sampled_kw':window.mean_sampled_kw,
            'rebound_kwh':window.rebound_energy_kwh,'shifted_kwh':window.shifted_energy_kwh,
            'runner_wall_seconds':window.candidate.wall_seconds,
            'input_sha256':window.candidate.input_sha256,
            'candidate_run':str(Path(window.candidate.run_path).relative_to(out)),
            'power_sha256':window.candidate.power_sha256})
        print('OpenDC DC-C',hosts,'hosts, deferred',n,'=>',round(window.guaranteed_sampled_kw,6),'kW',flush=True)
    buf=io.StringIO(); writer=csv.DictWriter(buf,fieldnames=results[0].keys());writer.writeheader();writer.writerows(results)
    (out/'third_site_sweep.csv').write_text(buf.getvalue())
    manifest={'site':'dc-c','hosts':hosts,'fixed_jobs':25,'flexible_jobs':90,
      'mix':{'high_1900mhz':40,'medium_1250mhz':30,'low_650mhz':20},
      'deferral_minutes':30,'measurements':'real OpenDC native Parquet power and energy outputs',
      'request_interval_s':[START,END],'sample_period_s':150,
      'baseline_run':str(Path(baseline.run_path).relative_to(out)),'baseline_power_sha256':baseline.power_sha256,
      'options':results}
    (out/'third_site_manifest.json').write_text(json.dumps(manifest,indent=2))
    return results

if __name__=='__main__':
    p=argparse.ArgumentParser();p.add_argument('--opendt-root',type=Path,required=True)
    p.add_argument('--out',type=Path,required=True);p.add_argument('--hosts',type=int,default=120)
    a=p.parse_args();run(a.opendt_root.resolve(),Path(__file__).resolve().parents[1],a.out.resolve(),a.hosts)
