"""Independently audit the native OpenDC evidence and study outputs."""
from __future__ import annotations
import argparse,csv,hashlib,json,math
from pathlib import Path

def rows(path):
    with path.open(newline='') as f:return list(csv.DictReader(f))

def digest(path):return hashlib.sha256(path.read_bytes()).hexdigest()

def verify(project:Path)->dict:
    root=project/'results'
    c=root/'site_c_120_host'
    meta=json.loads((c/'third_site_manifest.json').read_text())
    baseline=c/meta['baseline_run']
    base_vals={int(r['time_s']):float(r['power_kw']) for r in rows(baseline/'power.csv')}
    assert len(meta['options'])==6
    source_hashes=[];checked=0
    for v in meta['options']:
        folder=c/v['candidate_run']
        record=json.loads((folder/'manifest.json').read_text())
        assert record['run_kind']=='actual_java_opendc'
        assert digest(folder/'power.csv')==record['power_csv_sha256']
        assert list((folder/'output').rglob('powerSource.parquet'))
        assert list((folder/'output').rglob('task.parquet'))
        assert (folder/'runner.log').is_file()
        assert v['power_sha256']==record['power_sha256']
        assert v['input_sha256']==record['input_sha256']
        samples=rows(folder/'power.csv')
        assert len(samples)==record['sample_count']
        cand={int(r['time_s']):float(r['power_kw']) for r in samples}
        for r in samples:
            assert math.isfinite(float(r['power_kw'])) and float(r['power_kw'])>=0
            assert math.isfinite(float(r['energy_kwh_in_sample']))
        interval=[base_vals[t]-cand[t] for t in range(1950,3601,150)]
        assert abs(min(interval)-v['minimum_sampled_kw'])<2e-7
        assert abs(sum(interval)/len(interval)-v['mean_sampled_kw'])<2e-7
        source_hashes.append(record['input_sha256']);checked+=len(samples)
    assert len(set(source_hashes))==6
    protocol=json.loads((root/'real_three_site_protocol/real_three_site_federation.json').read_text())
    assert protocol['three_site_grid']['accepted'] and protocol['three_site_grid']['activated_kw']==3
    assert abs(protocol['three_site_grid']['sampled_aggregate_kw']-3.8178111)<1e-6
    assert protocol['site_a_unreachable']['offline_site']=='dc-a'
    assert protocol['site_a_unreachable']['activated_sites']==['dc-b','dc-c']
    assert protocol['site_a_unreachable']['activated_kw']==2
    assert abs(protocol['site_a_unreachable']['sampled_aggregate_kw']-2.3855895)<1e-6
    for case in protocol.values():
        for msg in case['trace']:
            assert not any(term in str(msg).lower() for term in ('job_id','critical-','batch-'))
    physical=rows(root/'coordination_mechanisms/three_site_real_power_trace.csv')
    window=[float(r['reduction_kw']) for r in physical if 1800<int(r['time_s'])<=3600]
    assert len(window)==12 and min(window)>3.8178
    plus=sum(float(r['reduction_kw'])*150/3600 for r in physical if 1800<int(r['time_s'])<=3600)
    minus=sum(float(r['reduction_kw'])*150/3600 for r in physical if int(r['time_s'])>3600)
    assert abs(plus+minus)<1e-5
    summary=json.loads((root/'coordination_mechanisms/coordination_summary.json').read_text())
    assert summary['cases']['policy_bottleneck']['federated']['met']
    assert not summary['cases']['policy_bottleneck']['static']['met']
    assert summary['cases']['site_a_offline_grid_wide']['federated']['met']
    assert not summary['cases']['site_a_offline_east_feeder_only']['federated']['met']
    plots=sorted((project/'plots/coordination_mechanisms').glob('*.png'))
    assert len(plots)==8 and all(p.stat().st_size>15000 for p in plots)
    audit={'passed':True,'new_native_dc_c_scenarios':6,'new_native_dc_c_power_rows_verified':checked,
        'three_site_real_protocol_cases':2,
        'three_site_native_minimum_reduction_kw':min(window),
        'three_site_shifted_energy_kwh':plus,
        'three_site_rebound_energy_kwh':-minus,
        'plot_count':len(plots),'private_job_names_absent_from_protocol_log':True,
        'hashes':{'third_site_sweep_csv':digest(c/'third_site_sweep.csv'),
                  'three_site_trace_csv':digest(root/'coordination_mechanisms/three_site_real_power_trace.csv'),
                  'exact_regime_csv':digest(root/'coordination_mechanisms/exact_coordination_regimes.csv')}}
    (root/'coordination_mechanisms/study_audit.json').write_text(json.dumps(audit,indent=2))
    return audit

if __name__=='__main__':
    p=argparse.ArgumentParser();p.add_argument('--project',type=Path,default=Path(__file__).resolve().parents[1]);a=p.parse_args()
    print(json.dumps(verify(a.project.resolve()),indent=2))
