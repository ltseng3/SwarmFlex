"""Actual OpenDC heterogeneous CPU-intensity sensitivity (site-local only).

Uses same immutable DatacenterSimulator adapter, with 85 flexible tasks at
three CPU-utilization levels. Distinct OpenDC Parquet runs, no toy predictions.
"""
from __future__ import annotations
import argparse
import csv
import io
import json
from pathlib import Path
from swarmflex.adapters.opendt_bundled import OpenDTBundledAdapter
from swarmflex.adapters.opendt_native import ComputeProfile
from swarmflex.ports import ScheduleChange
from two_site_real import create_site_jobs, REQUEST_START, REQUEST_END, TOTAL_HORIZON

LEVELS={"low":650.,"medium":1250.,"high":1900.}

def run(*,opendt:Path,project:Path,root:Path)->dict:
    site="dc-a"
    jobs=create_site_jobs(site,85)
    topo=json.loads((opendt/'workload/SURF/topology.json').read_text())
    topo['clusters'][0]['hosts'][0]['count']=150
    topo_path=root/'config'/'topology.json'
    topo_path.parent.mkdir(parents=True,exist_ok=True)
    topo_path.write_text(json.dumps(topo,indent=2))
    # Three job classes with genuinely distinct CPU utilization, but same
    # vCPU allocation and duration. Fixed jobs remain high intensity.
    batch=[j for j in jobs if j.movable]
    groups={'low':batch[0:30],'medium':batch[30:60],'high':batch[60:85]}
    profiles={j.job_id:ComputeProfile(16,2100,16000,1900) for j in jobs}
    for tier,jobs_in_tier in groups.items():
        for j in jobs_in_tier:
            profiles[j.job_id]=ComputeProfile(16,2100,16000,LEVELS[tier])
    adapter=OpenDTBundledAdapter(site_id=site,opendt_root=opendt,
        topology_json=topo_path,java_source=project/'java',
        run_root=root/'simulator',job_profiles=profiles,timeout_s=240)
    baseline=adapter.trace(site,jobs)
    before={p.time_s:p.power_kw for p in baseline.samples}
    tgrid=range(REQUEST_START+150,REQUEST_END+150,150)
    result=[]
    selected={"none":[],**groups,"all":batch}
    for name,group in selected.items():
        shifted=adapter._schedule(jobs,REQUEST_START,
                                  ScheduleChange({j.job_id:REQUEST_END for j in group}))
        trace=adapter.trace(site,shifted)
        after={p.time_s:p.power_kw for p in trace.samples}
        diffs=[before[t]-after[t] for t in tgrid]
        rebound=sum(max(0.,after[t]-before[t])*150/3600 for t in before
                    if REQUEST_END<t<TOTAL_HORIZON)
        rec={'tier':name,'cpu_usage_mhz':LEVELS.get(name, None),
            'jobs_deferred':len(group),'minimum_sampled_kw':min(diffs),
            'mean_sampled_kw':sum(diffs)/len(diffs),
            'mean_reduction_w_per_job':(sum(diffs)/len(diffs))*1000/len(group) if group else 0,
            'rebound_energy_kwh':rebound,'runner_wall_seconds':trace.wall_seconds,
            'scenario_path':str(Path(trace.run_path).relative_to(root))}
        result.append(rec)
    root.mkdir(parents=True,exist_ok=True)
    csvpath=root/'heterogeneous_sensitivity.csv'
    with csvpath.open('w',newline='') as f:
        w=csv.DictWriter(f,fieldnames=list(result[0]));w.writeheader();w.writerows(result)
    report={'source':'actual OpenDT bundled OpenDC Java runner',
        'site':site,'cohorts':{k:len(v) for k,v in groups.items()},
        'cpu_usage_mhz_per_core':LEVELS,'fixed_jobs':50,
        'flexible_jobs':85,'host_count':150,'sample_interval_s':150,
        'request_window_s':[REQUEST_START,REQUEST_END],
        'records':result,'limitations':[
            'CPU power model inherited from supplied SURF example; no meter calibration',
            'Homogeneous duration, memory and CPU count within each intensity tier',
            'Scenario power is IT-only and not a realistic cross-DC WAN transfer']}
    (root/'heterogeneous_report.json').write_text(json.dumps(report,indent=2))
    print(json.dumps({'records':result},indent=2))
    return report

if __name__=='__main__':
    parser=argparse.ArgumentParser()
    parser.add_argument('--opendt-root',required=True,type=Path)
    parser.add_argument('--out',required=True,type=Path)
    args=parser.parse_args()
    run(opendt=args.opendt_root.resolve(),project=Path(__file__).resolve().parents[1],
        root=args.out.resolve())
