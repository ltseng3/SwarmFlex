"""Check paired controls, verify fault injection, and summarize wall-clock latency."""
import csv
import json
from collections import Counter, defaultdict
from pathlib import Path
import numpy as np

ROOT = Path(__file__).resolve().parent
EXPECTED = {
    "normal": (1300, 1300, 9, 1),
    "delay": (1300, 1300, 9, 1),
    "reserve_drop": (1450, 1450, 14, 2),
    "activation_drop": (800, 800, 9, 1),
    "lost_ack": (800, 1300, 9, 1),
}

def load(file):
    with file.open() as src:
        return list(csv.DictReader(src))

def write(file, rows):
    with file.open("w", newline="") as out:
        writer = csv.DictWriter(out, fieldnames=list(rows[0]))
        writer.writeheader()
        writer.writerows(rows)

def validate(dataset, rows, idcol, pairs, modes, cases):
    groups = defaultdict(dict)
    for row in rows:
        key = (row["scenario"], int(row[idcol]))
        mode = row["transport"]
        assert mode not in groups[key]
        groups[key][mode] = row
        values = tuple(int(row[x]) for x in ("ack_kw", "observed_kw", "calls", "attempts"))
        assert values == EXPECTED[row["scenario"]]
    assert set(groups) == {(s, i) for s in cases for i in range(pairs)}
    assert all(set(pair) == set(modes) for pair in groups.values())
    out = []
    for s in cases:
        for m in modes:
            arr = np.array([float(groups[(s,i)][m]["elapsed_ms"]) for i in range(pairs)])
            assert np.isfinite(arr).all() and np.all(arr>0)
            out.append(dict(dataset=dataset, scenario=s, transport=m, n=pairs,
                            median_ms=np.median(arr),p95_ms=np.quantile(arr, .95),
                            ack_kw=EXPECTED[s][0], observed_kw=EXPECTED[s][1]))
    return out

baseline=load(ROOT/"baseline/data/trials.csv")
calls=load(ROOT/"baseline/data/requests.csv")
thread=load(ROOT/"threaded/matched-trials.csv")
overlap=load(ROOT/"baseline/data/overlap.csv")
assert len(overlap)==30 and all(0 <= int(r["accepted"]) <= 2 and int(r["duplicates"])==0 for r in overlap)
summary=validate("baseline",baseline,"repeat",30,["In-process","Redis"],list(EXPECTED))
summary+=validate("threaded",thread,"pair",60,["Direct TCP","Redis"],["normal","reserve_drop","lost_ack"])
trace=defaultdict(list)
for c in calls:
    trace[(int(c["repeat"]),c["scenario"],c["transport"])].append(c)
for b in baseline:
    key=(int(b["repeat"]),b["scenario"],b["transport"])
    assert len(trace[key]) == int(b["calls"])
    other="Redis" if key[2]=="In-process" else "In-process"
    def signature(rows):
        return [tuple(r[k] for k in ("site","kind","status","request_bytes","reply_bytes")) for r in rows]
    assert signature(trace[key]) == signature(trace[key[:2]+(other,)])
norm=[r for r in summary if r["scenario"]=="normal"]
write(ROOT/"summary.csv",summary)
report=dict(baseline_trials=len(baseline),baseline_calls=len(calls),threaded_trials=len(thread),
            overlap_pairs=len(overlap),overlap_accepted_requests=sum(int(r["accepted"]) for r in overlap),
            duplicate_jobs=sum(int(r["duplicates"]) for r in overlap),normal=norm)
(ROOT/"audit.json").write_text(json.dumps(report,indent=2)+"\n")
print(json.dumps(report,indent=2))
