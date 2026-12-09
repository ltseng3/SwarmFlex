"""Coordination-mechanism study using genuine OpenDC flexibility menus.

Site menus are derived from real OpenDC baseline/counterfactual samples.
The policy selection, outages, local permission changes, timing and Monte Carlo
are explicitly modeled (NOT native OpenDC nor actual WAN execution).
Only (capacity, price, rebound) site bids enter the dispatcher; private jobs
and individual job identifiers never enter cross-site decision logic.
"""
from __future__ import annotations
import argparse,csv,json,random,itertools,math
from dataclasses import asdict,dataclass
from pathlib import Path
from typing import Iterable,Mapping

SITES=('dc-a','dc-b','dc-c')
FEEDERS={'dc-a':'east','dc-b':'east','dc-c':'west'}
PRICE_FACTORS={'dc-a':1.0,'dc-b':1.15,'dc-c':0.9} # SYNTHETIC bid costs per batch deferral

@dataclass(frozen=True)
class Offer:
    capacity_kw:float
    price_units:float
    rebound_kwh:float
    # jobs_deferred is used only in local evaluation of the chosen offer.
    # The central decision routine operates on public fields above only.
    jobs_deferred:int=0

@dataclass(frozen=True)
class Dispatch:
    policy:str
    requested_kw:float
    delivered_kw:float
    met:bool
    cost_units:float
    job_minutes:float
    rebound_kwh:float
    selected:dict[str,int]


def load_menus(root:Path)->dict[str,list[Offer]]:
    sources={
      'dc-a':root/'results/two_dc_energy_audited/parameter_sweep.csv',
      'dc-b':root/'results/two_dc_energy_audited/parameter_sweep.csv',
      'dc-c':root/'results/site_c_120_host/third_site_sweep.csv',
    }
    menus={}
    for site,path in sources.items():
        if not path.is_file():raise FileNotFoundError(path)
        with path.open(newline='') as f:
            rows=[x for x in csv.DictReader(f) if x['site']==site]
        offers=[Offer(float(x['minimum_sampled_kw']),
                      float(x['deferred_jobs'])*PRICE_FACTORS[site],
                      float(x['rebound_kwh']),int(x['deferred_jobs'])) for x in rows]
        offers.sort(key=lambda x:x.jobs_deferred)
        if not offers or offers[0].capacity_kw>1e-9:
            raise ValueError('every menu must include a do-nothing scenario')
        if any(b.capacity_kw+1e-6<a.capacity_kw for a,b in zip(offers,offers[1:])):
            raise ValueError('site flexibility must not fall when more jobs are deferred')
        menus[site]=offers
    return menus


def filter_menus(menus:Mapping[str,list[Offer]], *, available:set[str]|None=None,
                 policy_cap:Mapping[str,int]|None=None, feeder:str|None=None)->dict[str,list[Offer]]:
    """Local policy caps restrict indices in a private site menu, not visible jobs."""
    available=set(SITES) if available is None else available
    caps=policy_cap or {}
    out={}
    for site in SITES:
        options=menus[site]
        if feeder is not None and FEEDERS[site]!=feeder:continue
        if site not in available:continue
        limit=min(caps.get(site,len(options)-1),len(options)-1)
        out[site]=options[:max(0,limit)+1]
    return out


def bundle(policy:str,demand:float,menus:Mapping[str,list[Offer]],chosen:Mapping[str,int])->Dispatch:
    used={site:menus[site][idx] for site,idx in chosen.items()}
    capacity=sum(o.capacity_kw for o in used.values())
    return Dispatch(policy,demand,round(capacity,9),bool(capacity+1e-8>=demand),
        round(sum(o.price_units for o in used.values()),4),
        float(sum(o.jobs_deferred*30 for o in used.values())),
        round(sum(o.rebound_kwh for o in used.values()),8),dict(chosen))


def federated(menus:Mapping[str,list[Offer]],demand:float)->Dispatch:
    """Negotiated tier offers, greedy marginal price per incremental kW.

    This is a policy simulator informed by genuine OpenDC offers, not a gRPC WAN run.
    Its input is capacity+price+rebound; it does not inspect private jobs.
    """
    selection={site:0 for site in menus}
    for _ in range(sum(len(v) for v in menus.values())):
        result=bundle('federated_greedy',demand,menus,selection)
        if result.met:return result
        candidates=[]
        for site,idx in selection.items():
            opts=menus[site]
            if idx+1>=len(opts):continue
            old,new=opts[idx],opts[idx+1]
            gain=new.capacity_kw-old.capacity_kw
            if gain<=1e-8:continue
            # All terms below are public bid terms, not private workload data.
            incremental_cost=new.price_units-old.price_units
            candidates.append((incremental_cost/gain, -gain, site))
        if not candidates:return result
        _,_,best=min(candidates)
        selection[best]+=1
    return bundle('federated_greedy',demand,menus,selection)


def oracle(menus:Mapping[str,list[Offer]],demand:float)->Dispatch:
    """Full-menu combinatorial lower-cost benchmark with zero communications."""
    sites=tuple(menus)
    outcomes=[]
    for indices in itertools.product(*(range(len(menus[s])) for s in sites)):
        sel=dict(zip(sites,indices))
        result=bundle('omniscient_oracle',demand,menus,sel)
        if result.met:
            outcomes.append((result.cost_units,result.delivered_kw-demand,
                             result.job_minutes,tuple(indices),result))
    if outcomes:return min(outcomes,key=lambda t:t[:4])[-1]
    return bundle('omniscient_oracle',demand,menus,{s:len(menus[s])-1 for s in sites})


def static_quota(nominal:Mapping[str,list[Offer]],current:Mapping[str,list[Offer]],
                 demand:float,feeder:str|None=None)->Dispatch:
    """Prearranged capacity-proportional quotas, no reallocation when sites shrink.

    Quotas assigned against nominal maxima, not current availability; independent
    sites satisfy their original quota if possible. All such comparisons use
    *the same* native OpenDC-derived operating options as federated/oracle.
    """
    nominated={s:opts[-1].capacity_kw for s,opts in nominal.items()
               if feeder is None or FEEDERS[s]==feeder}
    denom=sum(nominated.values())
    chosen={}
    for site,options in current.items():
        quota=demand*nominated[site]/denom if denom else 0
        chosen[site]=next((i for i,o in enumerate(options) if o.capacity_kw+1e-8>=quota),
                          len(options)-1)
    return bundle('static_quota',demand,current,chosen)


def evaluate(menus, demand, *, available=None, caps=None, feeder=None):
    loc=filter_menus(menus,available=available,policy_cap=caps,feeder=feeder)
    return {name:algo(loc,demand) for name,algo in [('federated',federated),('oracle',oracle)]} | {
        'static':static_quota(menus,loc,demand,feeder=feeder)}


def sampled_trials(menus, *, demand:float=2.0, outage_p:float=.15,
                   policy_shrink_p:float=.2, trials:int=1000,seed:int=20261121):
    rng=random.Random(seed)
    totals={p:{'met':0,'delivered_kw':0.,'cost_when_met':0.,'jobs_when_met':0,
               'successful_cases':0,'gap_to_oracle_units':0.} for p in ('static','federated','oracle')}
    cases=[]
    cached_scenarios={}
    for j in range(trials):
        alive={s for s in SITES if rng.random()>=outage_p}
        caps={}
        for s in alive:
            if rng.random()<policy_shrink_p:
                # Independently chosen site-level safety/SLO limits on action menus.
                caps[s]=rng.choice([2,3,4])
        key=(tuple(sorted(alive)),tuple(sorted(caps.items())),demand)
        if key not in cached_scenarios:
            cached_scenarios[key]=evaluate(menus,demand,available=alive,caps=caps)
        results=cached_scenarios[key]
        oracle_res=results['oracle']
        for method,r in results.items():
            t=totals[method]
            t['met']+=int(r.met)
            t['delivered_kw']+=r.delivered_kw
            if r.met:
                t['cost_when_met']+=r.cost_units
                t['jobs_when_met']+=r.job_minutes
                t['successful_cases']+=1
                if oracle_res.met:t['gap_to_oracle_units']+=r.cost_units-oracle_res.cost_units
        if j<8:
            cases.append({'available_sites':sorted(alive),'policy_index_caps':caps,
             'outcomes':{p:asdict(r) for p,r in results.items()}})
    for t in totals.values():
        t['success_rate']=t['met']/trials
        t['mean_delivered_kw']=t['delivered_kw']/trials
        t['mean_cost_given_success']=(t['cost_when_met']/t['successful_cases'] if t['successful_cases'] else None)
        t['mean_job_minutes_given_success']=(t['jobs_when_met']/t['successful_cases'] if t['successful_cases'] else None)
        t['mean_cost_gap_given_success']=(t['gap_to_oracle_units']/t['successful_cases'] if t['successful_cases'] else None)
    return totals,cases



def exact_success_regimes(menus, *, shrink_probability:float=.2):
    """Enumerate all 5^3 local states exactly, rather than estimating a rate.

    Each site is either offline, unrestricted, or subject to one of three
    equally likely local policy caps (tier 2/3/4). Independent sites.
    """
    records=[]
    for p in [i*.05 for i in range(9)]:
        status=('offline','full','limited2','limited3','limited4')
        probabilities={'offline':p,'full':(1-p)*(1-shrink_probability),
           **{f'limited{j}':(1-p)*shrink_probability/3 for j in (2,3,4)}}
        for demand in [round(x*.25,2) for x in range(1,18)]:
            w_fed=w_static=0.0
            for states in itertools.product(status,repeat=len(SITES)):
                weight=math.prod(probabilities[state] for state in states)
                if weight==0:continue
                available={site for site,state in zip(SITES,states) if state!='offline'}
                caps={site:int(state.replace('limited',''))
                      for site,state in zip(SITES,states) if state.startswith('limited')}
                current=filter_menus(menus,available=available,policy_cap=caps)
                max_cap=sum(v[-1].capacity_kw for v in current.values())
                success_fed=(max_cap+1e-8>=demand)
                result_static=static_quota(menus,current,demand)
                w_fed+=weight*int(success_fed)
                w_static+=weight*int(result_static.met)
            records.append({'outage_probability_assumed':p,'demand_kw':demand,
                'federated_success_probability_exact':w_fed,
                'static_success_probability_exact':w_static,
                'advantage_probability_points':100*(w_fed-w_static)})
    return records

def run(root:Path,out:Path, trials:int=1000)->dict:
    out.mkdir(parents=True,exist_ok=True)
    menus=load_menus(root)
    summaries={'open_dc_capacities_kw':{site:round(m[-1].capacity_kw,7) for site,m in menus.items()},
               'full_capability_kw':round(sum(m[-1].capacity_kw for m in menus.values()),7),
               'price_factors_synthetic':PRICE_FACTORS, 'feeders':FEEDERS}
    with (out/'site_offer_menus.csv').open('w',newline='') as f:
        writer=csv.DictWriter(f,fieldnames=['site','offer_tier','capacity_kw','price_units','rebound_kwh','jobs_deferred_LOCAL_EVALUATION_ONLY'])
        writer.writeheader()
        for s,opts in menus.items():
            for ix,o in enumerate(opts):
                writer.writerow({'site':s,'offer_tier':ix,'capacity_kw':o.capacity_kw,'price_units':o.price_units,
                    'rebound_kwh':o.rebound_kwh,'jobs_deferred_LOCAL_EVALUATION_ONLY':o.jobs_deferred})

    demand_records=[]
    for demand in [round(x*.1,2) for x in range(5,43)]:
        r=evaluate(menus,demand)
        for name,item in r.items():
            demand_records.append({'demand_kw':demand,'policy':name,'met':int(item.met),
               'delivered_kw':item.delivered_kw,'shortfall_kw':round(max(0,demand-item.delivered_kw),8),
               'job_minutes':item.job_minutes,'price_units':item.cost_units,
               'overdelivery_kw':round(max(0,item.delivered_kw-demand),8)})
    write_csv(out/'demand_stress.csv',demand_records)

    # Policy bottleneck: some private DC policies cap how many offer tiers are available.
    bottleneck=evaluate(menus,2.8,caps={'dc-a':4,'dc-c':2})
    # Site A outage: global grid may use B and C, east-feeder cannot use C.
    global_resp=evaluate(menus,1.75,available={'dc-b','dc-c'})
    east_resp=evaluate(menus,1.75,available={'dc-b','dc-c'},feeder='east')
    single_outage=[]
    for missing in ('none',)+SITES:
        available=set(SITES) if missing=='none' else set(SITES)-{missing}
        for request in (1.75,2.0,2.5):
            result=evaluate(menus,request,available=available)
            for name,r in result.items():
                single_outage.append({'outage':missing,'request_kw':request,'policy':name,
                   'delivered_kw':r.delivered_kw,'met':int(r.met),
                   'shortfall_kw':round(max(0,request-r.delivered_kw),8)})
    write_csv(out/'single_site_outages.csv',single_outage)

    outage=[]
    for probability in (0,.05,.10,.15,.20,.25,.30,.35,.40):
        aggregate,_=sampled_trials(menus,demand=2.0,outage_p=probability,
             policy_shrink_p=.2,trials=trials,seed=20261121+int(probability*1000))
        for name,stats in aggregate.items():
            outage.append({'outage_probability_assumed':probability,'policy':name,
                **{k:stats[k] for k in ('success_rate','mean_delivered_kw','mean_cost_given_success','mean_cost_gap_given_success')}})
    write_csv(out/'availability_monte_carlo.csv',outage)
    regimes=exact_success_regimes(menus)
    write_csv(out/'exact_coordination_regimes.csv',regimes)

    # Stylized communications model: three request/ack phases in parallel,
    # plus 5 seconds for a (cached) site-local decision. Missed deadline => no
    # valid federation action. No actual WAN or live SwarmAgents timing.
    latency=[]
    latency_cache={p:sampled_trials(menus,demand=2.0,outage_p=p,policy_shrink_p=.2,
        trials=trials,seed=20261121+int(p*1000))[0] for p in (0.0,.15)}
    for rtt in (.5,1,3,5,10,15,20,25,30,35,40,50,60):
        for deadline in (60,120,300):
            for outage_p in (0.0,.15):
                # Analytic condition for no discovery retry; Monte Carlo unavailability
                # probabilities re-used from the same declared stochastic experiment.
                t=5+3*rtt + (rtt if outage_p else 0)
                rates=latency_cache[outage_p]
                for name,stats in rates.items():
                    effective=stats['success_rate'] if name in ('static','oracle') or t<=deadline else 0.0
                    latency.append({'round_trip_seconds_assumed':rtt,'deadline_seconds':deadline,
                        'outage_probability_assumed':outage_p,'policy':name,
                        'modeled_coordination_seconds':0.0 if name in ('static','oracle') else t,
                        'successful_by_deadline_probability':effective})
    write_csv(out/'latency_deadline_model.csv',latency)

    summary_cases={'policy_bottleneck':{p:asdict(r) for p,r in bottleneck.items()},
      'site_a_offline_grid_wide':{p:asdict(r) for p,r in global_resp.items()},
      'site_a_offline_east_feeder_only':{p:asdict(r) for p,r in east_resp.items()}}
    summary_cases['target_3kw']={p:asdict(r) for p,r in evaluate(menus,3.0).items()}
    summary_cases['target_4kw_infeasible']={p:asdict(r) for p,r in evaluate(menus,4.0).items()}
    summary_cases['two_dc_2kw']={p:asdict(r) for p,r in evaluate(menus,2.0,available={'dc-a','dc-b'}).items()}
    summaries['cases']=summary_cases
    best=max(regimes,key=lambda r:r['advantage_probability_points'])
    summaries['maximum_exact_success_advantage'] = best
    summaries['assumptions']={
      'physical_backend':'OpenDT-bundled real OpenDC (12 previous runs, six new third-site runs)',
      'federation_backend':'trace-driven policy experiment; NOT a live distributed network experiment',
      'power_basis':'minimum delivered reduction across 12 real OpenDC 150-second samples from minutes 30 to 60',
      'workload_change':'site-private non-preemptive postponement by 30 minutes',
      'opportunity_cost':'site-specific synthetic bid units per deferred job',
      'local_policy_shrink':'20 percent chance a live site offers only tiers 0-2, 0-3 or 0-4, uniformly',
      'site_outage':'independent Bernoulli site outage known before requesting offers, not failure during activation',
      'transport_latency':'stylized parallel three-RTT commitment, assumed site planning 5s and retry RTT if outages',
      'baseline':'fixed capacity-weighted preassigned quotas; no reallocation after local capacity loss',
      'centralized_reference':'full-information combinatorial menu optimizer, zero transaction latency',
      'multiagent_method':'greedy marginal-price negotiation over site-offered tier menus; no shared job queues',
      'locational_constraint':'east feeder includes DC A/B, west feeder includes DC C; illustrative topology only',
      'caveats':'site prices, outages, timeouts, and policy limits assumed; only physical operating options are OpenDC-measured'}
    (out/'coordination_summary.json').write_text(json.dumps(summaries,indent=2))
    print(json.dumps({'capacities':summaries['open_dc_capacities_kw'],
      'selected_cases':{k:{p:{'met':v['met'],'delivered_kw':v['delivered_kw'],'cost_units':v['cost_units']}
        for p,v in d.items()} for k,d in summary_cases.items()}},indent=2))
    return summaries


def write_csv(path:Path,rows:list[dict]):
    if not rows:raise ValueError('no study rows')
    with path.open('w',newline='') as f:
        w=csv.DictWriter(f,fieldnames=list(rows[0]));w.writeheader();w.writerows(rows)

if __name__=='__main__':
    p=argparse.ArgumentParser();p.add_argument('--root',type=Path,default=Path(__file__).resolve().parents[1])
    p.add_argument('--out',type=Path,required=True);p.add_argument('--trials',type=int,default=1000)
    a=p.parse_args();run(a.root.resolve(),a.out.resolve(),a.trials)
