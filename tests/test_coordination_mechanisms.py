"""Study checks: separate actual OpenDC physics from modeled coordination."""
from __future__ import annotations
import csv, json, math
from pathlib import Path
import pytest
from coordination_mechanisms import (
    load_menus, evaluate, exact_success_regimes, oracle, federated, filter_menus,
    static_quota, sampled_trials,
)
from coordination_water_toy import water_options, REQ_STORAGE_M3, PUMP_KW

ROOT = Path(__file__).resolve().parents[1]
MENUS = load_menus(ROOT)


def test_all_three_site_real_opendc_options_are_anchored():
    assert {site:len(menu) for site,menu in MENUS.items()} == {'dc-a':6,'dc-b':6,'dc-c':6}
    assert MENUS['dc-c'][-1].capacity_kw == pytest.approx(1.1218644,abs=1e-6)
    assert sum(v[-1].capacity_kw for v in MENUS.values()) == pytest.approx(3.8178111,abs=1e-6)


def test_offer_curves_monotone_and_rebound_positive():
    for opts in MENUS.values():
        for x,y in zip(opts,opts[1:]):
            assert y.capacity_kw >= x.capacity_kw
            assert y.rebound_kwh >= x.rebound_kwh
        assert opts[0].capacity_kw == 0
        assert opts[-1].rebound_kwh>0


def test_no_single_dc_can_deliver_2kw_but_pool_can():
    for site in MENUS:
        assert not federated({site:MENUS[site]},2).met
    assert federated(MENUS,2).met


def test_oracle_has_no_greater_cost_if_both_succeed():
    for target in (.3,.7,1,1.4,2,2.4,2.8,3.0,3.6):
        f=federated(MENUS,target);o=oracle(MENUS,target)
        assert f.met == o.met
        if f.met:assert o.cost_units <= f.cost_units+1e-8


def test_infeasible_request_is_rejected_by_all():
    for r in evaluate(MENUS,4.0).values():assert not r.met


def test_site_policy_constrained_pool_beats_old_static_quotas():
    result=evaluate(MENUS,2.8,caps={'dc-a':4,'dc-c':2})
    assert result['federated'].met and result['oracle'].met
    assert not result['static'].met
    assert result['federated'].delivered_kw >= 2.8


def test_grid_locality_rules_out_west_dc_for_east_feeder():
    assert evaluate(MENUS,1.75,available={'dc-b','dc-c'})['federated'].met
    for r in evaluate(MENUS,1.75,available={'dc-b','dc-c'},feeder='east').values():
        assert not r.met


def test_pump_requires_physical_buffer_before_it_can_offer():
    assert REQ_STORAGE_M3 == pytest.approx(1.08)
    assert PUMP_KW == pytest.approx(.5886)
    assert len(water_options(0.7))==1
    assert len(water_options(1.2))==2
    just_dc={'dc-a':MENUS['dc-a'],'dc-b':MENUS['dc-b']}
    assert not federated(just_dc,3.1).met
    assert federated(just_dc|{'pump':water_options(1.2)},3.1).met


def test_exact_availability_advantage_and_mc_agreement():
    exact=[r for r in exact_success_regimes(MENUS)
            if abs(r['outage_probability_assumed']-.15)<1e-10 and r['demand_kw']==2.0][0]
    assert .85 < exact['federated_success_probability_exact'] < .92
    assert .50 < exact['static_success_probability_exact'] < .57
    rates,_=sampled_trials(MENUS,demand=2.0,outage_p=.15,trials=2000,seed=111)
    for pol,actual in [('federated',exact['federated_success_probability_exact']),
                       ('static',exact['static_success_probability_exact'])]:
        assert abs(rates[pol]['success_rate']-actual)<.05


def test_native_c_scenario_files_exist_and_match_output_hash():
    import hashlib
    manifest_path=ROOT/'results/site_c_120_host/third_site_manifest.json'
    if not manifest_path.exists():pytest.skip('external native C site experiment not generated')
    meta=json.loads(manifest_path.read_text())
    assert len(meta['options'])==6
    for option in meta['options']:
        folder=Path(option['candidate_run'])
        # Archive portability: actual run dirs may be relocated after packing.
        if not folder.exists():
            folder=ROOT/'results/site_c_120_host/simulator/sites/dc-c'/folder.name
        assert folder.joinpath('manifest.json').is_file()
        rows=list(csv.DictReader(folder.joinpath('power.csv').open()))
        assert len(rows)>=48
        assert hashlib.sha256(folder.joinpath('power.csv').read_bytes()).hexdigest()==json.loads((folder/'manifest.json').read_text())['power_csv_sha256']


def test_three_site_real_power_conserves_deferred_energy_within_horizon():
    path=ROOT/'results/coordination_mechanisms/three_site_real_power_trace.csv'
    if not path.exists():pytest.skip('combined native traces not generated')
    rows=list(csv.DictReader(path.open()))
    reduction=[(int(r['time_s']),float(r['reduction_kw'])) for r in rows]
    assert all(abs(v)<1e-8 for t,v in reduction if t<=1800)
    assert min(v for t,v in reduction if 1800<t<=3600)==pytest.approx(3.8178111,abs=1e-6)
    positive=sum(v*150/3600 for t,v in reduction if 1800<t<=3600)
    negative=sum(v*150/3600 for t,v in reduction if t>3600)
    assert positive == pytest.approx(-negative,abs=1e-5)
