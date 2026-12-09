"""Run from SwarmFlex root after existing coordination and water studies.
Uses existing OpenDC-derived menus, not a new native simulation.
"""
import argparse
import csv
import json
import sys
from pathlib import Path
import matplotlib
matplotlib.use('Agg')
import matplotlib.pyplot as plt


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument('--run', type=Path, required=True)
    p.add_argument('--repo', type=Path, default=Path.cwd())
    args = p.parse_args()
    root = args.repo.resolve()
    sys.path.insert(0, str(root / 'experiments'))
    from coordination_mechanisms import load_menus, federated, static_quota, oracle
    from coordination_water_toy import water_options
    run = args.run.resolve()
    out = run / 'power_audience_plots'
    out.mkdir(exist_ok=True)

    def rows(name):
        with (run / name).open(newline='') as f:
            return list(csv.DictReader(f))

    def save(fig, ax, title, ylabel):
        ax.set_title(title, fontsize=14, fontweight='bold')
        ax.set_ylabel(ylabel)
        ax.grid(axis='y', alpha=.22)
        ax.spines[['right', 'top']].set_visible(False)
        fig.tight_layout(rect=(0,.06,1,1))

    def export(fig, name, note):
        fig.text(.5,.015,note,ha='center',fontsize=8)
        for ext in ('png','pdf'):
            fig.savefig(out / f'{name}.{ext}', dpi=300, bbox_inches='tight')
        plt.close(fig)

    exact = sorted((r for r in rows('exact_coordination_regimes.csv') if float(r['demand_kw']) == 2), key=lambda r: float(r['outage_probability_assumed']))
    fig, ax = plt.subplots(figsize=(8.5,4.8))
    x = [100*float(r['outage_probability_assumed']) for r in exact]
    for label, key, marker in [('Adaptive coordination','federated_success_probability_exact','o'),('Fixed allocation','static_success_probability_exact','s')]:
        ax.plot(x,[100*float(r[key]) for r in exact],marker=marker,label=label)
    ax.set(xlabel='Assumed site unavailability (%)',ylim=(0,105))
    ax.legend(frameon=False)
    save(fig,ax,'Adaptive allocation improves modeled availability','Probability of meeting 2 kW (%)')
    export(fig,'01_coordination_under_faults','Exact enumeration; 20% conditional chance of local tier restrictions; not field reliability.')

    summary = json.loads((run/'coordination_summary.json').read_text())['cases']
    def bars(case, name, title):
        results = summary[case]
        fig,ax=plt.subplots(figsize=(8,4.6))
        keys=['static','federated','oracle']
        values=[results[k]['delivered_kw'] for k in keys]
        bs=ax.bar(['Fixed allocation','Adaptive coordination','Ideal menu optimizer'],values)
        ax.bar_label(bs,fmt='%.3f',padding=3)
        ax.axhline(results['static']['requested_kw'],linestyle='--',label='Requested reduction')
        ax.set_ylim(0,max(max(values),results['static']['requested_kw'])*1.25)
        ax.legend(frameon=False)
        save(fig,ax,title,'Modeled reduction (kW)')
        export(fig,name,'OpenDC-derived offers; trace-driven policy comparison, not native protocol execution.')
    bars('policy_bottleneck','02_operating_restrictions','Adaptation compensates for local operating restrictions')

    water=[r for r in rows('pump_scenarios.csv') if r['policy']=='federated']
    fig,ax=plt.subplots(figsize=(8,4.6))
    bs=ax.bar([r['storage_m3'] for r in water],[float(r['delivered_kw']) for r in water])
    ax.bar_label(bs,fmt='%.3f',padding=3)
    ax.axhline(3.1,linestyle='--',label='3.1 kW target')
    ax.set(xlabel='Usable water storage (m³)',ylim=(0,4))
    ax.legend(frameon=False)
    save(fig,ax,'Water storage unlocks electrical flexibility','Modeled reduction (kW)')
    export(fig,'03_water_storage','OpenDC-derived DC offers + analytical pump; full 30-minute interruption; no hydraulic simulation.')

    # New combination of existing policy functions; same nominal portfolio and target.
    menus=load_menus(root)
    nominal={s:menus[s] for s in ('dc-a','dc-b')}
    nominal['water-pump-east']=water_options(1.2)
    records=[]
    for unavailable in ('none','dc-a','dc-b','water-pump-east'):
        for storage in (.7,1.2):
            current={s:opts for s,opts in nominal.items() if s!=unavailable}
            if 'water-pump-east' in current:
                current['water-pump-east']=water_options(storage)
            for label, result in [('fixed',static_quota(nominal,current,1.75)),('adaptive',federated(current,1.75)),('oracle',oracle(current,1.75))]:
                records.append(dict(unavailable=unavailable,storage_m3=storage,policy=label,target_kw=1.75,modeled_reduction_kw=result.delivered_kw,met=result.met))
    with (out/'cross_domain_faults.csv').open('w',newline='') as f:
        w=csv.DictWriter(f,fieldnames=list(records[0]));w.writeheader();w.writerows(records)
    fig,ax=plt.subplots(figsize=(9,5))
    conditions=[('dc-a',.7),('dc-a',1.2),('dc-b',.7),('dc-b',1.2)]
    for i,policy in enumerate(('fixed','adaptive')):
        values=[next(r['modeled_reduction_kw'] for r in records if r['unavailable']==s and r['storage_m3']==v and r['policy']==policy) for s,v in conditions]
        bs=ax.bar([j+(i-.5)*.36 for j in range(len(conditions))],values,width=.36,label=policy.capitalize()+' allocation' if i==0 else 'Adaptive coordination')
        ax.bar_label(bs,fmt='%.2f',padding=3,fontsize=9)
    ax.set_xticks(range(len(conditions)),[f'{s.upper()} unavailable\n{v} m³ storage' for s,v in conditions])
    ax.axhline(1.75,linestyle='--',label='Fixed 1.75 kW target')
    ax.set_ylim(0,2.5)
    ax.legend(frameon=False,loc='upper left')
    save(fig,ax,'Water flexibility can compensate for an unavailable computing site','Modeled reduction (kW)')
    export(fig,'04_cross_domain_faults','New policy-level scenario; analytical pump and archived OpenDC menus; outages known before allocation.')
    print(f'Wrote four PNG/PDF figure pairs and cross_domain_faults.csv to {out}')

if __name__ == '__main__':
    main()
