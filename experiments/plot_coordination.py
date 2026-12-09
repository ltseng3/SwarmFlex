"""Publication-style figures from actual OpenDC offers and explicit policy scenarios."""
from __future__ import annotations
import argparse,csv,json
from pathlib import Path
import matplotlib.pyplot as plt
import matplotlib.ticker as mtick
import numpy as np

plt.rcParams.update({
  'figure.dpi':120,'savefig.dpi':190,'font.size':10.2,'axes.titlesize':13,
  'axes.titleweight':'semibold','axes.labelsize':10,'axes.spines.top':False,
  'axes.spines.right':False,'axes.grid':True,'grid.alpha':.22,'lines.linewidth':2.1,
  'figure.facecolor':'white','axes.facecolor':'white',
})
POL={'static':'Fixed quotas','federated':'Federated offers','oracle':'Full-info oracle'}
PAL={'static':'#D18C46','federated':'#0E8191','oracle':'#5B6BB0'}

def read(path):
    with path.open(newline='') as f:return list(csv.DictReader(f))

def save(fig,out,name):
    fig.savefig(out/name,bbox_inches='tight',facecolor='white');plt.close(fig)


def make(root,out):
    out.mkdir(parents=True,exist_ok=True)
    data=root/'results/coordination_mechanisms'
    menus=read(data/'site_offer_menus.csv')
    # 01 — the only simulated physics input to the policy study
    fig,ax=plt.subplots(figsize=(8.4,4.5),constrained_layout=True)
    for site,label in [('dc-a','DC A: CPU-intensive'),('dc-b','DC B: CPU-intensive'),('dc-c','DC C: mixed CPU intensity')]:
        rows=sorted((r for r in menus if r['site']==site),key=lambda r:int(r['offer_tier']))
        ax.plot([int(r['jobs_deferred_LOCAL_EVALUATION_ONLY']) for r in rows],
                [float(r['capacity_kw']) for r in rows],marker='o',ms=5,label=label)
    ax.set(xlabel='Locally postponed jobs (30 minutes each)',ylabel='Minimum sampled reduction (kW)',
        title='Physical flexibility menus from real OpenDC runs')
    ax.legend(frameon=False,loc='upper left');ax.set_ylim(bottom=0)
    save(fig,out,'01_native_site_flexibility.png')

    # 02 — identify where coordination is useful (exact enumeration of local states)
    regimes=read(data/'exact_coordination_regimes.csv')
    ps=sorted({float(r['outage_probability_assumed']) for r in regimes})
    ts=sorted({float(r['demand_kw']) for r in regimes})
    values={(float(r['outage_probability_assumed']),float(r['demand_kw'])):float(r['advantage_probability_points']) for r in regimes}
    Z=np.array([[values[(p,t)] for t in ts] for p in ps]);fig,ax=plt.subplots(figsize=(9,4.8),constrained_layout=True)
    ext=(min(ts)-.125,max(ts)+.125,min(ps)-.025,max(ps)+.025)
    im=ax.imshow(Z,origin='lower',interpolation='nearest',aspect='auto',extent=ext,cmap='YlGnBu',vmin=0,vmax=65)
    cbar=fig.colorbar(im,ax=ax,pad=.02,shrink=.92);cbar.set_label('Success-probability gain (percentage points)')
    ax.set(xlabel='Requested reduction (kW)',ylabel='Independent site-outage probability',
        title='Where adaptive coordination helps: exactly enumerated regimes')
    ax.yaxis.set_major_formatter(mtick.PercentFormatter(1.0))
    ax.text(.02,.96,'Real OpenDC site capacities + assumed outages / local SLO caps',
            transform=ax.transAxes,va='top',color='#24313A',fontsize=9,
            bbox=dict(facecolor='white',alpha=.85,edgecolor='none',pad=4))
    save(fig,out,'02_coordination_regime_heatmap.png')

    # 03 — exact probability and stochastic check
    x=[float(r['outage_probability_assumed']) for r in regimes if float(r['demand_kw'])==2.0]
    fed=[float(r['federated_success_probability_exact']) for r in regimes if float(r['demand_kw'])==2.0]
    sta=[float(r['static_success_probability_exact']) for r in regimes if float(r['demand_kw'])==2.0]
    mc=read(data/'availability_monte_carlo.csv')
    fig,ax=plt.subplots(figsize=(8.5,4.4),constrained_layout=True)
    ax.plot(x,fed,marker='o',color=PAL['federated'],label='Adaptive: exact')
    ax.plot(x,sta,marker='s',color=PAL['static'],label='Fixed quota: exact')
    for policy,color,mark in [('federated',PAL['federated'],'x'),('static',PAL['static'],'x')]:
        points=[r for r in mc if r['policy']==policy]
        ax.scatter([float(r['outage_probability_assumed']) for r in points],
                   [float(r['success_rate']) for r in points],color=color,marker=mark,s=42,
                   label=f'{POL[policy]}: 1,000-trial check',zorder=4)
    ax.set(xlabel='Assumed site-outage probability',ylabel='Probability of meeting 2 kW',ylim=(0,1.04),
           title='Site failures: dynamic reallocation versus preassigned quotas')
    ax.xaxis.set_major_formatter(mtick.PercentFormatter(1.0));ax.yaxis.set_major_formatter(mtick.PercentFormatter(1.0))
    ax.legend(frameon=False,loc='lower left',fontsize=9,ncol=2)
    save(fig,out,'03_outage_robustness.png')

    # 04 — tradeoff: request stress and incurred scheduling burden.
    demand=read(data/'demand_stress.csv')
    fig,ax=plt.subplots(figsize=(8.5,4.5),constrained_layout=True)
    for p in ('static','federated','oracle'):
        rows=[r for r in demand if r['policy']==p and int(r['met'])]
        ax.plot([float(r['demand_kw']) for r in rows],
                [float(r['job_minutes'])/60 for r in rows],label=POL[p],color=PAL[p])
    ax.axvline(3.8178111,color='gray',ls='--',lw=1.4,label='Total DC capacity: 3.82 kW')
    ax.set(xlabel='Requested reduction (kW)',ylabel='Aggregate postponed compute (job-hours)',
        title='Coordination also changes the amount of work disturbed')
    ax.legend(frameon=False,loc='upper left',fontsize=9)
    save(fig,out,'04_workload_disruption_cost.png')

    # 05 — stylized latency sensitivity, explicitly NOT WAN measurements
    lat=read(data/'latency_deadline_model.csv')
    fig,ax=plt.subplots(figsize=(8.3,4.4),constrained_layout=True)
    for pol in ('static','federated','oracle'):
        rows=sorted([r for r in lat if r['policy']==pol and float(r['deadline_seconds'])==120
                     and abs(float(r['outage_probability_assumed'])-.15)<1e-7],key=lambda r:float(r['round_trip_seconds_assumed']))
        ax.plot([float(r['round_trip_seconds_assumed']) for r in rows],
                [float(r['successful_by_deadline_probability']) for r in rows],marker='o',label=POL[pol],color=PAL[pol])
    ax.set(xlabel='Assumed round-trip latency per phase (seconds)',
        ylabel='On-time 2 kW fulfillment probability',ylim=(-.02,1.05),
        title='Communication becomes a liability near the 120-second deadline')
    ax.yaxis.set_major_formatter(mtick.PercentFormatter(1.0))
    ax.text(.02,.08,'Model: 3 sequential RTTs + 5 s planning; +1 RTT if any site unavailable',
        transform=ax.transAxes,fontsize=8.5)
    ax.legend(frameon=False,fontsize=9)
    save(fig,out,'05_coordination_latency_tradeoff.png')

    # 06 — locality: physically inadmissible remote DC cannot supply east feeder
    summary=json.loads((data/'coordination_summary.json').read_text())['cases']
    a=summary['site_a_offline_grid_wide'];b=summary['site_a_offline_east_feeder_only']
    fig,ax=plt.subplots(figsize=(8.3,4.4),constrained_layout=True)
    labels=['System-wide grid request','East-feeder-only request']
    x=np.arange(2);width=.34
    ax.bar(x-width/2,[a['federated']['delivered_kw'],b['federated']['delivered_kw']],width,
           label='Federated',color=PAL['federated'])
    ax.bar(x+width/2,[a['static']['delivered_kw'],b['static']['delivered_kw']],width,
           label='Fixed quotas',color=PAL['static'])
    ax.axhline(1.75,color='black',ls='--',lw=1.5,label='Required 1.75 kW')
    ax.set(xticks=x,xticklabels=labels,ylabel='Available sampled reduction (kW)',
        ylim=(0,2.4),title='Spatial constraints can eliminate the pooling advantage')
    ax.legend(frameon=False,fontsize=9)
    ax.text(.02,.94,'DC A offline; DC C is on a different feeder',transform=ax.transAxes,va='top',fontsize=9)
    save(fig,out,'06_grid_location_matters.png')

    # 07 — physically transparent simplified pump, not water-network simulator
    water=read(data/'pump_scenarios.csv')
    pts=sorted([r for r in water if r['policy']=='federated'],key=lambda r:float(r['storage_m3']))
    fig,ax=plt.subplots(figsize=(8.0,4.3),constrained_layout=True)
    xx=np.arange(len(pts))
    ax.bar(xx,[float(r['delivered_kw']) for r in pts],color=['#B3B7BC','#B3B7BC','#0E8191'])
    ax.axhline(3.1,color='black',ls='--',label='East feeder requires 3.1 kW')
    ax.set(xticks=xx,xticklabels=[r['storage_m3']+' m³' for r in pts],
           xlabel='Usable pump buffer/storage',ylabel='Maximum coordinated reduction (kW)',
           ylim=(0,3.65),title='Cross-domain flexibility only helps when water delivery permits it')
    ax.legend(frameon=False,loc='upper left',fontsize=9)
    ax.text(.02,.89,'Pump: 0.6 L/s, 60 m head, 60% efficiency; needs 1.08 m³ buffer',
            transform=ax.transAxes,fontsize=9)
    save(fig,out,'07_water_storage_coupling.png')

    # 08 — all actual OpenDC site baseline / full postponement traces
    ab=read(root/'results/two_dc_energy_audited/power_trace.csv')
    m=json.loads((root/'results/site_c_120_host/third_site_manifest.json').read_text())
    def load_curve(path):
        folder=Path(path)
        if not folder.exists():
            folder=root/'results/site_c_120_host/simulator/sites/dc-c'/folder.name
        return {int(r['time_s']):float(r['power_kw']) for r in read(folder/'power.csv')}
    bc=load_curve(m['baseline_run'])
    cc=load_curve(m['options'][-1]['candidate_run'])
    A={};B={}
    for row in ab:
        t=int(row['time_s'])
        if row['site']=='dc-a':A[t]=(float(row['baseline_kw']),float(row['coordinated_kw']))
        if row['site']=='dc-b':B[t]=(float(row['baseline_kw']),float(row['coordinated_kw']))
    # The OpenDC terminal stop-event sample is not a normal demand interval.
    # Exclude it rather than creating a spurious final spike in the figure.
    times=sorted(t for t in (set(A)&set(B)&set(bc)&set(cc)) if t < 9000)
    base=[A[t][0]+B[t][0]+bc[t] for t in times]
    active=[A[t][1]+B[t][1]+cc[t] for t in times]
    fig,ax=plt.subplots(figsize=(9,4.5),constrained_layout=True)
    ax.axvspan(30,60,alpha=.10,color='#0E8191',label='Requested 30-minute relief')
    ax.axvspan(90,120,alpha=.08,color='#D18C46',label='Rebound period')
    ax.plot([t/60 for t in times],base,label='No deferral — real OpenDC',color=PAL['static'])
    ax.plot([t/60 for t in times],active,label='All eligible jobs postponed — real OpenDC',color=PAL['federated'])
    ax.set(xlabel='Simulated time (minutes)',ylabel='Combined IT demand (kW)',
           title='All three DCs: flexibility relief and subsequent rebound')
    ax.legend(frameon=False,fontsize=9,loc='upper right')
    save(fig,out,'08_real_opendc_rebound.png')
    # Export the measured physics trace, no assumed uncertainty.
    with (data/'three_site_real_power_trace.csv').open('w',newline='') as f:
        writer=csv.DictWriter(f,['time_s','baseline_kw','postponed_kw','reduction_kw']);writer.writeheader()
        for t,b,a in zip(times,base,active):
            writer.writerow({'time_s':t,'baseline_kw':round(b,9),'postponed_kw':round(a,9),'reduction_kw':round(b-a,9)})
    print('generated',len(list(out.glob('*.png'))),'plots; baseline/candidate trace samples',len(times))

if __name__=='__main__':
    p=argparse.ArgumentParser();p.add_argument('--root',type=Path,default=Path(__file__).resolve().parents[1]);p.add_argument('--out',type=Path,required=True)
    a=p.parse_args();make(a.root.resolve(),a.out.resolve())
