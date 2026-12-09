"""Transparent illustrative pump/storage coupling; NOT a hydraulic simulator.

The water offer is derived from flow/head/efficiency and usable storage, then
negotiated alongside real OpenDC DC menus at the same feeder.
"""
from __future__ import annotations
import argparse,csv,json
from dataclasses import asdict
from pathlib import Path
from coordination_mechanisms import Offer,load_menus,oracle,federated

RHO=1000.0; G=9.81;Q_M3_S=0.0006;HEAD_M=60.0;ETA=0.60;WINDOW_S=1800
PUMP_KW=RHO*G*Q_M3_S*HEAD_M/ETA/1000.0
REQ_STORAGE_M3=Q_M3_S*WINDOW_S

def water_options(usable_m3:float)->list[Offer]:
    can_stop=usable_m3+1e-12>=REQ_STORAGE_M3
    return [Offer(0.,0.,0.,0)]+([Offer(PUMP_KW,24.,PUMP_KW*.5,0)] if can_stop else [])

def run(root:Path,out:Path)->dict:
    out.mkdir(parents=True,exist_ok=True)
    menus=load_menus(root)
    scenarios={}
    for capacity in (0.0,0.7,1.2):
        options={'dc-a':menus['dc-a'],'dc-b':menus['dc-b'],
                 'water-pump-east':water_options(capacity)}
        for method,fn in [('federated',federated),('oracle',oracle)]:
            result=fn(options,3.1)
            scenarios[f'{method}/tank_{capacity:.1f}m3']=asdict(result)
    metadata={'flow_liters_per_second':Q_M3_S*1000,'head_m':HEAD_M,
      'pump_efficiency':ETA,'electrical_power_kw':PUMP_KW,
      'window_minutes':WINDOW_S/60,'required_usable_storage_m3':REQ_STORAGE_M3,
      'feeder':'east','grid_requirement_kw':3.1,
      'disclaimer':'pump model is simple mass-balance and hydraulic power, not hydraulic network co-simulation',
      'scenarios':scenarios}
    (out/'pump_storage_scenarios.json').write_text(json.dumps(metadata,indent=2))
    rows=[]
    for key,result in scenarios.items():
        method,tank=key.split('/');rows.append({'policy':method,'storage_m3':float(tank.replace('tank_','').replace('m3','')),
        'grid_target_kw':3.1,'delivered_kw':result['delivered_kw'],
        'met':result['met'],'pump_power_kw':PUMP_KW,'storage_required_m3':REQ_STORAGE_M3})
    with (out/'pump_scenarios.csv').open('w',newline='') as f:
        w=csv.DictWriter(f,fieldnames=list(rows[0]));w.writeheader();w.writerows(rows)
    print(json.dumps(metadata,indent=2))
    return metadata

if __name__=='__main__':
    p=argparse.ArgumentParser();p.add_argument('--root',type=Path,default=Path(__file__).resolve().parents[1]);p.add_argument('--out',type=Path,required=True)
    a=p.parse_args();run(a.root.resolve(),a.out.resolve())
