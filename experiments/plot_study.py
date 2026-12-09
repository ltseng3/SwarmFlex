"""Publication-ready exploratory figures from *measured OpenDC* output CSVs.

No data synthesis is performed in plotting. OpenDC samples are IT-only kW.
"""
from __future__ import annotations
import argparse
import csv
import json
from collections import defaultdict
from pathlib import Path
import matplotlib
matplotlib.use('Agg')
import matplotlib.pyplot as plt
import numpy as np


def read_rows(path):
    with path.open(newline='') as f:
        return list(csv.DictReader(f))


def style(ax, title, xlabel='Elapsed simulation time (min)', ylabel='IT power (kW)'):
    ax.set_title(title, fontweight='semibold', fontsize=12, pad=12)
    ax.set_xlabel(xlabel)
    ax.set_ylabel(ylabel)
    ax.grid(True, linewidth=0.5, alpha=0.3)
    for edge in ('top','right'):
        ax.spines[edge].set_visible(False)


def save(fig, path):
    fig.tight_layout(pad=2)
    fig.savefig(path, dpi=200, bbox_inches='tight')
    plt.close(fig)


def plot(out:Path, figures:Path, heterogeneous:Path|None=None)->list[Path]:
    figures.mkdir(parents=True, exist_ok=True)
    data=read_rows(out/'power_trace.csv')
    report=json.loads((out/'experiment_report.json').read_text())
    start, end=report['assumptions']['window_s']
    times=sorted({int(row['time_s']) for row in data})
    sites=sorted({row['site'] for row in data})
    pivot={(r['site'],int(r['time_s'])):r for r in data}
    x=np.asarray(times)/60
    baseline=np.asarray([sum(float(pivot[(s,t)]['baseline_kw']) for s in sites) for t in times])
    candidate=np.asarray([sum(float(pivot[(s,t)]['coordinated_kw']) for s in sites) for t in times])
    paths=[]

    # 01 – Direct comparison of actual simulator power observations.
    fig,ax=plt.subplots(figsize=(10.4,4.5))
    ax.plot(x,baseline,label='Uncoordinated baseline',linewidth=2.1)
    ax.plot(x,candidate,label='Federated deferral',linewidth=2.1,linestyle='--')
    ax.axvline(start/60,linewidth=1.25,linestyle=':',label='Flexibility window boundaries')
    ax.axvline(end/60,linewidth=1.25,linestyle=':')
    ax.set_xlim(0,max(x)-2.5)
    style(ax,'Two autonomous DCs: aggregate OpenDC IT-power trace')
    ax.legend(loc='upper right',frameon=False)
    path=figures/'01_aggregate_power_trace.png';save(fig,path);paths.append(path)

    # 02 – Sampled site-specific reduction and rebound.
    fig,ax=plt.subplots(figsize=(10.4,4.5))
    for site in sites:
        y=[float(pivot[(site,t)]['reduction_kw']) for t in times]
        ax.plot(x,y,label=f'{site.upper()} — baseline minus coordinated',linewidth=1.9)
    ax.plot(x,baseline-candidate,label='Aggregate net reduction',linewidth=2.2,linestyle='--')
    ax.axhline(report['metrics']['requested_kw'],linestyle=':',linewidth=1.3,
               label='Requested aggregate reduction')
    ax.axhline(0,linewidth=0.8)
    ax.axvline(start/60,linestyle=':',linewidth=0.9)
    ax.axvline(end/60,linestyle=':',linewidth=0.9)
    style(ax,'Flexibility is temporary: reduction followed by delayed-work rebound',ylabel='Power difference (kW)')
    ax.set_xlim(0,max(x)-2.5)
    ax.legend(loc='lower left',fontsize=8,frameon=False)
    path=figures/'02_reduction_and_rebound.png';save(fig,path);paths.append(path)

    # 03 – True new OpenDC executions at different job deferral fractions.
    if (out/'parameter_sweep.csv').exists():
        sweep=read_rows(out/'parameter_sweep.csv')
        fig,ax=plt.subplots(figsize=(9.2,4.8))
        for site in sites:
            vals=sorted((r for r in sweep if r['site']==site),key=lambda z:int(z['deferred_jobs']))
            ax.plot([int(v['deferred_jobs']) for v in vals],
                    [float(v['minimum_sampled_kw']) for v in vals],
                    marker='o',markersize=5,linewidth=2,label=site.upper())
        ax.axhline(1.0,linestyle=':',linewidth=1.1,label='1 kW site-level reference')
        style(ax,'Demand flexibility versus number of deferred batch jobs',
              xlabel='Locally deferred batch jobs (each 16 CPU cores)',
              ylabel='Minimum sampled load reduction over 30 min (kW)')
        ax.legend(frameon=False)
        path=figures/'03_workload_sensitivity.png';save(fig,path);paths.append(path)

        # 04 – Measured runtime of each independent OpenDC candidate simulation.
        fig,ax=plt.subplots(figsize=(9.2,4.8))
        for site in sites:
            vals=sorted((r for r in sweep if r['site']==site),key=lambda z:int(z['deferred_jobs']))
            ax.plot([int(v['deferred_jobs']) for v in vals],
                    [float(v['runner_wall_seconds']) for v in vals],
                    marker='o',linewidth=1.8,label=site.upper())
        style(ax,'OpenDC scenario evaluation latency (same job count per site)',
              xlabel='Deferred batch jobs in candidate scenario',
              ylabel='Observed adapter + runner wall time (s)')
        ax.legend(frameon=False)
        path=figures/'04_scenario_runtime.png';save(fig,path);paths.append(path)

    # 05 – Demand shifting moves energy later; not a permanent energy saving.
    fig,ax=plt.subplots(figsize=(8.8,4.6))
    deliver=[report['metrics']['site_data'][s]['delivered_energy_kwh'] for s in sites]
    rebound=[report['metrics']['site_data'][s]['rebound_energy_kwh'] for s in sites]
    xs=np.arange(len(sites));width=.35
    ax.bar(xs-width/2,deliver,width,label='Temporarily avoided IT energy',hatch='//')
    ax.bar(xs+width/2,rebound,width,label='Later extra IT energy',hatch='..')
    ax.set_xticks(xs, [s.upper() for s in sites])
    style(ax,'Shifted computing energy: delivery window versus later rebound',
          xlabel='Autonomous DC site',ylabel='Energy from 150 s power samples (kWh)')
    ax.legend(frameon=False)
    path=figures/'05_energy_shift_and_rebound.png';save(fig,path);paths.append(path)

    # 06 – Real OpenDC sensitivity to CPU demand, with job count normalized.
    if heterogeneous is not None:
        tiers = read_rows(heterogeneous/'heterogeneous_sensitivity.csv')
        tiers = sorted((r for r in tiers if r['tier'] in ('low','medium','high')),
                       key=lambda r:float(r['cpu_usage_mhz']))
        fig,ax=plt.subplots(figsize=(8.9,4.7))
        utilization=[float(r['cpu_usage_mhz'])/2100*100 for r in tiers]
        per_job=[float(r['mean_reduction_w_per_job']) for r in tiers]
        ax.plot(utilization,per_job,marker='o',linewidth=2)
        for x0,y0,r in zip(utilization,per_job,tiers):
            ax.annotate(f"{r['tier']} (n={r['jobs_deferred']})",(x0,y0),
                        xytext=(0,10),textcoords='offset points',ha='center',fontsize=9)
        style(ax,'Real OpenDC sensitivity to CPU intensity of postponed jobs',
              xlabel='Per-core modeled CPU demand / capacity (%)',
              ylabel='Sampled IT power reduction per deferred job (W)')
        ax.set_xlim(20,100)
        ax.set_ylim(0,max(per_job)*1.22)
        path=figures/'06_cpu_intensity_sensitivity.png';save(fig,path);paths.append(path)

        fig,ax=plt.subplots(figsize=(8.9,4.6))
        homogeneous=next(float(r['minimum_sampled_kw']) for r in sweep
                         if r['site']=='dc-a' and int(r['deferred_jobs'])==85)
        heterogeneous_all=next(float(r['minimum_sampled_kw']) for r in read_rows(heterogeneous/'heterogeneous_sensitivity.csv')
                               if r['tier']=='all')
        labels=['85 uniformly CPU-heavy jobs','85 mixed CPU-intensity jobs']
        bars=ax.bar(labels,[homogeneous,heterogeneous_all],hatch=['//','..'])
        for b in bars:
            ax.text(b.get_x()+b.get_width()/2,b.get_height()+.025,f'{b.get_height():.3f} kW',
                    ha='center',va='bottom',fontsize=10)
        style(ax,'Workload composition changes the same 85-job flexibility offer',
              xlabel='Local workload composition, same DC-A host count',
              ylabel='Minimum 30-min sampled IT-power reduction (kW)')
        ax.set_ylim(0,max(homogeneous,heterogeneous_all)*1.23)
        path=figures/'07_homogeneous_vs_mixed.png';save(fig,path);paths.append(path)

    return paths


def main():
    parser=argparse.ArgumentParser()
    parser.add_argument('--run',type=Path,required=True)
    parser.add_argument('--out',type=Path,required=True)
    parser.add_argument('--heterogeneous-run',type=Path,default=None)
    a=parser.parse_args()
    for path in plot(a.run,a.out,a.heterogeneous_run):
        print(path)

if __name__=='__main__':main()
