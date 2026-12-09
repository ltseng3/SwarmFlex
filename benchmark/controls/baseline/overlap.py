"""Competing requests for the same time window and local workloads."""
from concurrent.futures import ThreadPoolExecutor
from threading import Barrier
from experiment import server, RedisBus, csv_file
from swarmflex.clock import VirtualClock
from swarmflex.contracts import FlexRequest
from swarmflex.demo import build_lab
from swarmflex.federation import FederationCoordinator


def main():
    rows=[]
    with server() as db:
        for repeat in range(30):
            clock=VirtualClock(0)
            bus=RedisBus(db)
            agents=build_lab(clock,bus,True)
            gate=Barrier(2)
            def negotiate(i):
                req=FlexRequest(f"overlap-{i}","feeder-east",1150,600,300,300)
                coord=FederationCoordinator(bus,clock)
                gate.wait()
                return coord.negotiate(req,tuple(a.site_id for a in agents))
            try:
                with ThreadPoolExecutor(2) as pool:
                    results=list(pool.map(negotiate,range(2)))
                held=[(a.site_id,j) for a in agents for r in a.reservations.values()
                      if r.state.value in {"armed","reserved","activated"} for j in r.job_ids]
                duplicates=len(held)-len(set(held))
                assert duplicates==0
                rows.append(dict(repeat=repeat,accepted=sum(r.accepted for r in results),
                                 held_jobs=len(held),duplicates=duplicates))
            finally:
                bus.close()
    csv_file("overlap.csv",rows)


if __name__=="__main__":
    main()
