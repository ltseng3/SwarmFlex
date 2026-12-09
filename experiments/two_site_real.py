"""Reproducible two-autonomous-DC experiment against genuine bundled OpenDC.

Artifacts: four real baseline/candidate Parquet runs, per-site trace CSVs,
versioned coordination messages, numerical metrics, and the model assumptions.
NO LIVE control of a DC, water system, or RTDS chassis is performed.
"""
from __future__ import annotations

import argparse
import csv
import json
import math
from dataclasses import asdict
from pathlib import Path

from swarmflex.adapters.opendt_bundled import OpenDTBundledAdapter
from swarmflex.adapters.opendt_native import ComputeProfile
from swarmflex.clock import VirtualClock
from swarmflex.contracts import FlexRequest
from swarmflex.federation import FederationCoordinator
from swarmflex.journal import SiteJournal
from swarmflex.local import MeasuredFlexSiteAgent
from swarmflex.ports import LocalJob, ScheduleChange
from swarmflex.transport import InMemoryTransport


REQUEST_START = 1800
REQUEST_END = 3600
TOTAL_HORIZON = 9000


def create_site_jobs(site: str, flexible: int) -> list[LocalJob]:
    """Private small-HPC-cluster synthetic workload, not real SURF replay."""
    if site == "dc-a":
        fixed = 50
        fixed1, fixed2 = 18, 16
    elif site == "dc-b":
        fixed = 35
        fixed1, fixed2 = 15, 10
    else:
        raise ValueError("unknown local site")
    jobs=[]
    for n in range(fixed):
        # Fixed service tasks: always-on jobs plus rolling arrivals at 10/20 minutes.
        s = 0 if n < fixed1 else 600 if n < fixed1+fixed2 else 1200
        jobs.append(LocalJob(f"{site}-critical-{n:03d}",s,TOTAL_HORIZON-s,
                             0,s,False))
    for n in range(flexible):
        # Batch work: submitted at t=1800, runs for an hour, can start at t=3600.
        # No mid-job suspension/preemption is assumed.
        jobs.append(LocalJob(f"{site}-batch-{n:03d}",REQUEST_START,3600,
                             0,4200,True))
    return jobs


def make_adapter(site, jobs, *, opendt:Path, project:Path, root:Path):
    model = json.loads((opendt/"workload/SURF/topology.json").read_text())
    # Fixed counts avoid oversubscription; site A and B are intentionally different.
    model["clusters"][0]["hosts"][0]["count"] = 150 if site == "dc-a" else 120
    topo_path = root/"config"/site/"topology.json"
    topo_path.parent.mkdir(parents=True, exist_ok=True)
    topo_path.write_text(json.dumps(model,indent=2))
    profiles={j.job_id:ComputeProfile(cpu_count=16,cpu_capacity_mhz=2100,
        mem_capacity_mb=16000,cpu_usage_mhz=1900) for j in jobs}
    return OpenDTBundledAdapter(site_id=site,opendt_root=opendt,
        topology_json=topo_path,java_source=project/"java",
        run_root=root/"simulator",job_profiles=profiles,
        timeout_s=240)


def traces_to_rows(site, baseline, candidate):
    b={s.time_s:s for s in baseline.samples}
    c={s.time_s:s for s in candidate.samples}
    if set(b)!=set(c):
        raise RuntimeError("unmatched simulation timestamps")
    return [{"site":site,"time_s":t,
             "baseline_kw":b[t].power_kw,"coordinated_kw":c[t].power_kw,
             "reduction_kw":b[t].power_kw-c[t].power_kw,
             "baseline_energy_kwh":b[t].energy_kwh_in_sample,
             "coordinated_energy_kwh":c[t].energy_kwh_in_sample,
             "energy_shift_kwh":b[t].energy_kwh_in_sample-c[t].energy_kwh_in_sample}
            for t in sorted(b)]


def run(*, opendt:Path, project:Path, root:Path, sweep:bool=True, inject_failure:bool=True)->dict:
    root.mkdir(parents=True, exist_ok=True)
    if any((root/"journals"/f"{site}.db").exists() for site in ("dc-a", "dc-b")):
        raise FileExistsError(
            "this output directory already holds durable federation journals; "
            "choose a fresh --out directory for a new scenario execution"
        )
    (root/"journals").mkdir(parents=True, exist_ok=True)
    clock = VirtualClock()
    transport = InMemoryTransport()
    coordinator=FederationCoordinator(transport,clock)
    agents={}
    models={}
    sites={"dc-a":85,"dc-b":75}
    for site,count in sites.items():
        jobs=create_site_jobs(site,count)
        model=make_adapter(site,jobs,opendt=opendt,project=project,root=root)
        agent=MeasuredFlexSiteAgent(site_id=site,grid_node="feeder-1",jobs=jobs,
            twin=model, clock=clock, journal=SiteJournal(str(root/"journals"/f"{site}.db")),
            unit_cost=10 if site=="dc-a" else 12, model_margin_kw=0.03)
        transport.register(site,agent)
        agents[site]=agent;models[site]=model
    request=FlexRequest(request_id="grid-flex-01", grid_node="feeder-1",
        reduction_kw=2, start_s=REQUEST_START, duration_s=REQUEST_END-REQUEST_START,
        response_deadline_s=1200)
    result=coordinator.negotiate(request,tuple(sites))
    if not result.accepted:raise RuntimeError(f"real-model federation rejected request: {result}")
    clock.advance_to(REQUEST_START)
    activation=coordinator.activate(result)
    if activation.confirmed_activation_kw < request.reduction_kw:
        raise RuntimeError("real-model federation failed to activate scheduled capacity")
    baseline_traces={}
    committed_traces={}
    source={}
    rows=[]
    for site,agent in agents.items():
        # Create original workload afresh; only the local agent owns the activated jobs.
        prior=create_site_jobs(site,sites[site])
        base=models[site].trace(site,prior)
        active=models[site].trace(site,agent.private_jobs())
        baseline_traces[site]=base
        committed_traces[site]=active
        rows.extend(traces_to_rows(site,base,active))
        source[site]={"baseline_run":str(Path(base.run_path).relative_to(root)),
                      "candidate_run":str(Path(active.run_path).relative_to(root)),
                      "baseline_power_sha256":base.power_sha256,
                      "candidate_power_sha256":active.power_sha256,
                      "baseline_wall_seconds":base.wall_seconds,
                      "candidate_wall_seconds":active.wall_seconds,
                      "private_jobs":len(prior),"flexible_jobs":sites[site],
                      "host_count":150 if site=="dc-a" else 120}
    (root/"power_trace.csv").write_text(_to_csv(rows))
    requested=list(range(REQUEST_START+150,REQUEST_END+150,150))
    per_site={}
    for site in sites:
        site_rows={r["time_s"]:r for r in rows if r["site"]==site}
        deliveries=[site_rows[t]["reduction_kw"] for t in requested]
        # Simple sampled peak reduction at the request window, and rebound in the next hour.
        rebound=sum(max(0.,-site_rows[t]["energy_shift_kwh"])
                    for t in site_rows if REQUEST_END<t<=TOTAL_HORIZON)
        per_site[site]={"minimum_sampled_kw":min(deliveries),
            "mean_sampled_kw":sum(deliveries)/len(deliveries),
            "delivered_energy_kwh":sum(site_rows[t]["energy_shift_kwh"] for t in requested),
            "rebound_energy_kwh":rebound}
    total=[sum(r["reduction_kw"] for r in rows if r["time_s"]==t) for t in requested]
    total_shifted_energy=sum(r["energy_shift_kwh"] for r in rows if r["time_s"] in requested)
    metrics={"requested_kw":request.reduction_kw,"reserved_kw":result.reserved_kw,
        "confirmed_activation_kw":activation.confirmed_activation_kw,
        "minimum_sampled_total_kw":min(total),"mean_sampled_total_kw":sum(total)/len(total),
        "delivered_energy_kwh":total_shifted_energy,
        "sample_interval_s":150,"checked_samples":len(requested),
        "activation_sites":list(activation.activated_sites),"site_data":per_site,
        "negotiation_attempts":result.attempts,
        "federation_message_counts":dict(transport.counts)}
    if metrics["minimum_sampled_total_kw"]+1e-6 < request.reduction_kw:
        raise RuntimeError("experiment failed: real sampled aggregate flexibility below promise")
    if any("job" in str(entry) for entry in transport.trace):
        raise RuntimeError("privacy leak in federation messages")
    scenarios={"normal": {"accepted":result.accepted, "confirmed_activation_kw":activation.confirmed_activation_kw,
                           "reservations":[asdict(c) for c in result.commitments]}}
    if inject_failure:
        # Independent federation experiment using the real, now-cached site forecasts.
        # A failure at reservation of the second DC must release first reservation.
        failure_root=root/"failure"
        failure_root.mkdir(parents=True, exist_ok=True)
        fail_clock=VirtualClock()
        tx=InMemoryTransport()
        for site, n in sites.items():
            tx.register(site,MeasuredFlexSiteAgent(site_id=site,grid_node="feeder-1",
                jobs=create_site_jobs(site,n),twin=models[site],clock=fail_clock,
                journal=SiteJournal(str(failure_root/f"{site}.db")),
                model_margin_kw=0.03))
        tx.fail_once.add(("dc-b","flex.reserve"))
        failure=FederationCoordinator(tx,fail_clock).negotiate(
            FlexRequest(request_id="grid-flex-fault",grid_node="feeder-1",
                reduction_kw=2,start_s=REQUEST_START,duration_s=1800,response_deadline_s=1200),tuple(sites))
        scenarios["reservation_failure"]={"accepted":failure.accepted,
            "reason":failure.reason,"attempts":failure.attempts,
            "messages":dict(tx.counts)}
        if failure.accepted:raise RuntimeError("failure scenario falsely committed 2kW")
    if sweep:
        points=[]
        for site,cap in sites.items():
            base_jobs=create_site_jobs(site,cap)
            baseline=baseline_traces[site]
            for deferred_count in sorted({0,15,30,45,60,cap}):
                chosen=[j for j in base_jobs if j.movable][:deferred_count]
                changes=ScheduleChange({j.job_id:REQUEST_END for j in chosen})
                modified=models[site].trace(site, models[site]._schedule(base_jobs, REQUEST_START, changes))
                before={s.time_s:s for s in baseline.samples}
                after={s.time_s:s for s in modified.samples}
                diffs=[before[t].power_kw-after[t].power_kw for t in requested]
                points.append({"site":site,"deferred_jobs":deferred_count,
                   "minimum_sampled_kw":min(diffs),"mean_sampled_kw":sum(diffs)/len(diffs),
                   "rebound_kwh":sum(max(0.,after[t].energy_kwh_in_sample-before[t].energy_kwh_in_sample)
                                     for t in before if REQUEST_END<t<=TOTAL_HORIZON),
                   "runner_wall_seconds":modified.wall_seconds,
                   "input_sha256":modified.input_sha256})
        (root/"parameter_sweep.csv").write_text(_to_csv(points))
    assumptions={"source":"user supplied opendt-master.zip, real bundled OpenDCExperimentRunner",
        "workloads":"synthetic; two autonomous sites, distinct baseline and deferrable batches",
        "site_a_hosts":150,"site_b_hosts":120,
        "site_a_critical_jobs":50,"site_b_critical_jobs":35,
        "site_a_deferrable_jobs":85,"site_b_deferrable_jobs":75,
        "cpu_cores_per_job":16,"cpu_capacity_mhz_per_core":2100,"cpu_usage_mhz_per_core":1900,
        "job_mem_mb":16000,"critical_start_seconds":[0,600,1200],
        "critical_end_s":TOTAL_HORIZON,"flexible_start_s":1800,"flexible_duration_s":3600,
        "flexible_latest_start_s":4200,"committed_deferred_start_s":3600,
        "window_s":[REQUEST_START,REQUEST_END],"sample_interval_s":150,
        "model":"SURF example calibrated MSE CPU power curve, not an empirical validation of these synthetic sites",
        "units":"IT-only power as reported by OpenDC powerSource; no cooling/PUE adjustment",
        "limitations":["All flexible batch jobs are postponed together (indivisible conservative offer)",
          "No live Kubernetes/Slurm scheduler or SwarmAgents WAN runtime", 
          "No RTDS or hydraulic simulation in this execution", 
          "Only 150s-sampled power reduction verified, not subsecond electrical guarantees",
          "Synthetic workloads chosen for repeatability; do not extrapolate to MW"]}
    report={"backend":"actual OpenDT bundled OpenDC runner",
            "assumptions":assumptions,"metrics":metrics,
            "scenarios":scenarios,"runs":source,
            "sweep_performed":sweep,
            "runner_provenance":str(opendt/"opendc/bin/OpenDCExperimentRunner/bin/OpenDCExperimentRunner")}
    (root/"experiment_report.json").write_text(json.dumps(report,indent=2))
    (root/"federation_trace.json").write_text(json.dumps(transport.trace,indent=2))
    print(json.dumps({"metrics":metrics,"scenarios":scenarios},indent=2))
    return report


def _to_csv(rows):
    if not rows:return ""
    fd=__import__("io").StringIO()
    writer=csv.DictWriter(fd,fieldnames=list(rows[0]))
    writer.writeheader();writer.writerows(rows)
    return fd.getvalue()


def main():
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument("--opendt-root",type=Path,required=True)
    p.add_argument("--out",type=Path,default=Path("results/two_dc_real"))
    p.add_argument("--no-sweep",action="store_true")
    p.add_argument("--no-fault",action="store_true")
    args=p.parse_args()
    run(opendt=args.opendt_root.resolve(),project=Path(__file__).resolve().parents[1],
        root=args.out.resolve(),sweep=not args.no_sweep,inject_failure=not args.no_fault)

if __name__=="__main__":main()
