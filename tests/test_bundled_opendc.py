"""Native-bundled runner checks. These tests execute actual OpenDC if available."""
from __future__ import annotations

import os
import sys
from pathlib import Path
import pytest

from swarmflex.adapters.opendt_bundled import OpenDTBundledAdapter
from swarmflex.adapters.opendt_native import ComputeProfile
from swarmflex.ports import CapabilityUnavailable, LocalJob, ScheduleChange

PROJECT = Path(__file__).resolve().parents[1]
UPSTREAM = Path(os.getenv('SWARMFLEX_OPENDT_ROOT', '')) if os.getenv('SWARMFLEX_OPENDT_ROOT') else None
MARK = pytest.mark.skipif(UPSTREAM is None or not (UPSTREAM/'opendc/bin/OpenDCExperimentRunner/bin/OpenDCExperimentRunner').exists(),
                          reason='real OpenDT runner unavailable: set SWARMFLEX_OPENDT_ROOT')


def make_native(tmp_path):
    jobs=[LocalJob('fixed',0,9000,0,0,False)]
    jobs += [LocalJob(f'batch-{i}',1800,3600,0,4200,True) for i in range(6)]
    profiles={j.job_id:ComputeProfile(16,2100,16000,1900) for j in jobs}
    assert UPSTREAM is not None
    adapter=OpenDTBundledAdapter(site_id='testsite',opendt_root=UPSTREAM,
        topology_json=UPSTREAM/'workload/SURF/topology.json',
        java_source=PROJECT/'java',run_root=tmp_path/'native',job_profiles=profiles)
    return adapter,jobs


def test_validation_does_not_need_a_runner(tmp_path):
    a=OpenDTBundledAdapter(site_id='ok',opendt_root=tmp_path,
         topology_json=tmp_path/'topology.json',java_source=tmp_path,
         run_root=tmp_path,job_profiles={})
    assert a.capabilities() >= {'observe','counterfactual','window_flexibility'}
    with pytest.raises(ValueError):a.trace('wrong-site',[LocalJob('x',0,120,0,0,False)])
    with pytest.raises(CapabilityUnavailable):a.trace('ok',[LocalJob('x',0,120,0,0,False)])
    with pytest.raises(ValueError):a._schedule([LocalJob('x',0,100,0,100,False)],0,ScheduleChange({'x':50}))
    with pytest.raises(ValueError):a._schedule([LocalJob('x',0,100,0,100,True)],50,ScheduleChange({'x':100}))


def test_bad_parquet_cache_rejected(tmp_path):
    a=OpenDTBundledAdapter(site_id='ok',opendt_root=tmp_path,
         topology_json=tmp_path/'topology.json',java_source=tmp_path,
         run_root=tmp_path,job_profiles={})
    with pytest.raises(CapabilityUnavailable):a._parse_power('time_s,power_kw,energy_kwh_in_sample\n10,nan,1.0\n')
    with pytest.raises(CapabilityUnavailable):a._parse_power('time_s,power_kw,energy_kwh_in_sample\n10,-3,1.0\n')
    with pytest.raises(CapabilityUnavailable):a._parse_power('time_s,power_kw,energy_kwh_in_sample\n10,1,1\n10,1,1\n')


@MARK
def test_real_runner_scenario_and_isolation(tmp_path):
    a,jobs=make_native(tmp_path)
    base=a.trace('testsite',jobs)
    changed=a.trace('testsite',a._schedule(jobs,1800,ScheduleChange({'batch-0':3600})))
    assert len(base.samples)>=20 and len(changed.samples)>=20
    assert base.power_sha256!=changed.power_sha256
    assert (Path(base.run_path)/'output').is_dir()
    assert len(list((Path(base.run_path)/'output').rglob('powerSource.parquet')))==1
    assert (Path(base.run_path)/'runner.log').is_file()
    assert base.samples!=changed.samples
    assert a.trace('testsite',jobs).input_sha256==base.input_sha256
    assert a.evaluate_window('testsite',1800,3600,jobs,ScheduleChange({'batch-0':3600})).guaranteed_sampled_kw>0
    with pytest.raises(ValueError):a.evaluate_window('testsite',1825,3600,jobs,ScheduleChange({}))
    with pytest.raises(ValueError):a.trace('site-b',jobs)
    # Corrupting cached data must *not* lead to a phantom flexibility offer.
    (Path(base.run_path)/'power.csv').write_text('tampered!')
    with pytest.raises(CapabilityUnavailable):a.trace('testsite',jobs)


@MARK
def test_real_runner_reproduces_same_site_trace_across_isolated_runs(tmp_path):
    """The same private jobs and topology must yield identical numerical traces."""
    first, jobs = make_native(tmp_path/'one')
    second, _ = make_native(tmp_path/'two')
    one=first.trace('testsite',jobs)
    two=second.trace('testsite',jobs)
    assert one.input_sha256 == two.input_sha256
    assert one.samples == two.samples
    assert one.run_path != two.run_path


@MARK
def test_real_fresh_vs_cached_window_predictions_are_identical(tmp_path):
    """Regression: no floating-point offer drift after installing Parquet cache."""
    a,jobs=make_native(tmp_path)
    change=ScheduleChange({'batch-0':3600,'batch-1':3600})
    first=a.evaluate_window('testsite',1800,3600,jobs,change)
    second=a.evaluate_window('testsite',1800,3600,jobs,change)
    assert first.guaranteed_sampled_kw==second.guaranteed_sampled_kw
    assert first.rebound_energy_kwh==second.rebound_energy_kwh
    assert first.baseline.samples==second.baseline.samples
    assert first.candidate.samples==second.candidate.samples
