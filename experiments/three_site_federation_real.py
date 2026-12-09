"""Actual SwarmFlex in-process reservation protocol with THREE genuine OpenDC sites.

Unlike the policy Monte Carlo, this runs the existing tested SiteAgent and
FederationCoordinator over deterministic in-memory message transport. OpenDC is
actual Java executable; no live gRPC, grid hardware, or real-world outage data.
"""
from __future__ import annotations
import argparse,json,csv
from dataclasses import asdict
from pathlib import Path
from swarmflex.clock import VirtualClock
from swarmflex.contracts import FlexRequest
from swarmflex.federation import FederationCoordinator
from swarmflex.journal import SiteJournal
from swarmflex.local import MeasuredFlexSiteAgent
from swarmflex.transport import InMemoryTransport
from swarmflex.ports import LocalJob
from two_site_real import create_site_jobs,make_adapter,REQUEST_START,REQUEST_END
from third_site_real import make_jobs as third_jobs,make_profiles
from swarmflex.adapters.opendt_bundled import OpenDTBundledAdapter


def run(opendt:Path, project:Path, out:Path)->dict:
    out.mkdir(parents=True,exist_ok=True)
    sites={ 'dc-a':create_site_jobs('dc-a',85),
            'dc-b':create_site_jobs('dc-b',75),
            'dc-c':third_jobs() }
    models={}
    for site,jobs in sites.items():
        if site in ('dc-a','dc-b'):
            models[site]=make_adapter(site,jobs,opendt=opendt,project=project,root=out)
        else:
            # Exact same topology/profile setup as the earlier independent DC C study
            topo=json.loads((opendt/'workload/SURF/topology.json').read_text())
            topo['clusters'][0]['hosts'][0]['count']=120
            cfg=out/'config'/'dc-c-topology.json';cfg.parent.mkdir(parents=True,exist_ok=True)
            cfg.write_text(json.dumps(topo,indent=2))
            models[site]=OpenDTBundledAdapter(site_id=site,opendt_root=opendt,
                topology_json=cfg,java_source=project/'java',run_root=out/'simulator',
                job_profiles=make_profiles(jobs),timeout_s=240)
    scenario_reports={}
    for scenario,request_kw,offline in [('three_site_grid',3,None),('site_a_unreachable',2,'dc-a')]:
        (out/'journals'/scenario).mkdir(parents=True,exist_ok=True)
        clock=VirtualClock();transport=InMemoryTransport()
        agents={}
        for site,jobs in sites.items():
            agent=MeasuredFlexSiteAgent(site_id=site,grid_node='system-wide',jobs=jobs,
                twin=models[site],clock=clock,
                journal=SiteJournal(str(out/'journals'/scenario/f'{site}.db')),
                model_margin_kw=.03)
            transport.register(site,agent);agents[site]=agent
        if offline:transport.unreachable.add(offline)
        request=FlexRequest(request_id=f'{scenario}-request',grid_node='system-wide',
            reduction_kw=request_kw,start_s=REQUEST_START,duration_s=REQUEST_END-REQUEST_START,
            response_deadline_s=1200)
        coordinator=FederationCoordinator(transport,clock)
        negotiation=coordinator.negotiate(request,tuple(sites))
        if not negotiation.accepted:raise RuntimeError(f'protocol rejected {scenario}: {negotiation.reason}')
        clock.advance_to(REQUEST_START)
        activation=coordinator.activate(negotiation)
        min_reductions={}
        for site in activation.activated_sites:
            baseline=models[site].trace(site,sites[site]);active=models[site].trace(site,agents[site].private_jobs())
            before={s.time_s:s.power_kw for s in baseline.samples}
            after={s.time_s:s.power_kw for s in active.samples}
            times=range(REQUEST_START+150,REQUEST_END+150,150)
            min_reductions[site]=min(before[t]-after[t] for t in times)
        if activation.confirmed_activation_kw<request_kw or sum(min_reductions.values())<request_kw:
            raise RuntimeError('commitment not backed by real OpenDC site power predictions')
        if any('job' in str(m).lower() for m in transport.trace):
            raise RuntimeError('private workload identifier leaked across federation')
        scenario_reports[scenario]={'request_kw':request_kw,
            'accepted':negotiation.accepted,'reserved_kw':negotiation.reserved_kw,
            'confirmed_activation_kw':activation.confirmed_activation_kw,
            'activated_sites':list(activation.activated_sites),
            'offline_site':offline,'sampled_minimum_kw_per_activated_site':min_reductions,
            'sampled_aggregate_kw':sum(min_reductions.values()),
            'message_counts':dict(transport.counts),
            'trace':transport.trace}
        print(scenario,request_kw,'kW requested; actual OpenDC',
              round(sum(min_reductions.values()),6),'kW; sites',list(activation.activated_sites),flush=True)
    (out/'real_three_site_federation.json').write_text(json.dumps(scenario_reports,indent=2))
    return scenario_reports

if __name__=='__main__':
    p=argparse.ArgumentParser();p.add_argument('--opendt-root',type=Path,required=True)
    p.add_argument('--out',type=Path,required=True)
    a=p.parse_args();run(a.opendt_root.resolve(),Path(__file__).resolve().parents[1],a.out.resolve())
