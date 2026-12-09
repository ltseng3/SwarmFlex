"""Check the site process identities, measured RPCs and summary against raw trials."""
import argparse
import csv
from collections import defaultdict
import hashlib
import json
import math
from pathlib import Path
import statistics

ROOT = Path(__file__).resolve().parents[1]
OUTCOMES = {'normal':(1300,1300), 'lost_ack':(800,1300), 'reserve_drop':(1450,1450)}

def read(path):
    with path.open(newline='') as f:
        return list(csv.DictReader(f))

def percentile95(xs):
    xs = sorted(xs)
    pos = .95 * (len(xs)-1)
    lo, hi = math.floor(pos), math.ceil(pos)
    return xs[lo] + (pos - lo) * (xs[hi] - xs[lo])

def audit(path):
    meta = json.loads((path/'metadata.json').read_text())
    trials, calls, summary = (read(path/n) for n in ['trials.csv','requests.csv','summary.csv'])
    all_pids = [meta['coordinator_pid'],meta['redis_pid'],*(v['pid'] for v in meta['sites'].values())]
    assert len(set(all_pids)) == 5 and meta['redis_client_tcp_nodelay']==1
    for filename, digest in meta['source_sha256'].items():
        file = ROOT.parent/filename
        assert hashlib.sha256(file.read_bytes()).hexdigest()==digest, filename
    def key(r):
        return (r['profile'],r['scenario'],int(r['pair']))
    def signature(records):
        return [tuple(v[col] for col in ['site','kind','status','request_bytes','reply_bytes']) for v in records]
    traces, matched, time_samples = defaultdict(list),defaultdict(dict),defaultdict(list)
    for c in calls:
        traces[(*key(c),c['transport'])].append(c)
    for t in trials:
        mode = t['transport']
        assert mode not in matched[key(t)]
        matched[key(t)][mode] = t
        trace = traces[(*key(t),mode)]
        assert len(trace)==int(t['calls'])
        assert [int(r['call']) for r in trace] == list(range(1,len(trace)+1))
        assert int(t['observed_kw']) == sum(int(t['dc-'+s+'_kw']) for s in 'abc')
        time_samples[float(t['remote_rtt_ms']),t['scenario'],mode].append(float(t['elapsed_ms']))
    for k,v in matched.items():
        a,b = v['Direct TCP'],v['Redis']
        assert {a['order'], b['order']}=={'0','1'}
        for col in ('ack_kw','observed_kw','attempts','calls','dc-a_kw','dc-b_kw','dc-c_kw'):
            assert a[col]==b[col]
        assert (int(a['ack_kw']),int(a['observed_kw']))==OUTCOMES[k[1]]
        assert signature(traces[(*k,'Direct TCP')])==signature(traces[(*k,'Redis')])
    pairs = meta["pairs_per_cell"]
    assert len(trials)==12*pairs and len(traces)==12*pairs and len(matched)==6*pairs
    assert len(calls)==sum(int(row["calls"]) for row in trials)
    assert len(summary)==6
    for s in summary:
        for label,mode in [('direct','Direct TCP'),('redis','Redis')]:
            samples = time_samples[float(s['remote_rtt_ms']),s['scenario'],mode]
            assert len(samples)==pairs
            assert math.isclose(statistics.median(samples),float(s[label+'_median_ms']))
            assert math.isclose(percentile95(samples),float(s[label+'_p95_ms']))
    result = dict(status='passed',seed=meta['seed'],measured_trials=len(trials),matched_pairs=len(matched),
                  checked_call_records=len(calls),verified_source_files=len(meta['source_sha256']),
                  distinct_process_ids=len(set(all_pids)),independently_recomputed_medians=12,
                  independently_recomputed_p95=12,outcome_and_message_trace_match=f"{6*pairs} of {6*pairs} pairs")
    (path/'audit.json').write_text(json.dumps(result,indent=2)+'\n')
    print(json.dumps(result))

if __name__=='__main__':
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument('result_directory',type=Path)
    audit(p.parse_args().result_directory)
