"""Validate measured trial pairs and generate the summary table and slide figure."""
import argparse
import csv
import json
from collections import defaultdict
from pathlib import Path

import matplotlib
matplotlib.use("Agg")
import matplotlib.pyplot as plt
from matplotlib.lines import Line2D
import numpy as np


TRANSPORTS = ("Direct TCP", "Redis")
SCENARIOS = ("normal", "reserve_drop", "lost_ack")
EXPECTED_KW = {"normal": (1300, 1300), "reserve_drop": (1450, 1450), "lost_ack": (800, 1300)}
BOOTSTRAP_RESAMPLES = 10000
BOOTSTRAP_SEED = 961


def load_pairs(path):
    groups = defaultdict(lambda: defaultdict(dict))
    with path.open(newline="") as source:
        for row in csv.DictReader(source):
            key = (float(row["remote_rtt_ms"]), row["scenario"])
            pair = int(row["pair"])
            mode = row["transport"]
            if mode not in TRANSPORTS or key[1] not in SCENARIOS:
                raise ValueError(f"Unknown trial condition {key}, {mode}")
            if mode in groups[key][pair]:
                raise ValueError(f"Duplicate observation in {key}, pair {pair}, {mode}")
            elapsed = float(row["elapsed_ms"])
            if not np.isfinite(elapsed) or elapsed <= 0:
                raise ValueError(f"Invalid latency in {key}, pair {pair}, {mode}")
            groups[key][pair][mode] = row
    if not groups:
        raise ValueError("No measurements")
    delays = sorted({key[0] for key in groups})
    reference_ids = set(next(iter(groups.values())))
    metadata_path = path.with_name("metadata.json")
    if metadata_path.is_file():
        metadata = json.loads(metadata_path.read_text(encoding="utf-8"))
        reference_ids = set(range(metadata["pairs_per_cell"]))
        declared_delays = sorted(metadata["profiles_rtt_ms"].values())
        if delays != declared_delays or metadata["rows"] != len(reference_ids) * len(groups) * 2:
            raise ValueError("Raw trial coverage differs from the run metadata")
    for delay in delays:
        for scenario in SCENARIOS:
            condition = (delay, scenario)
            pairs = groups.get(condition, {})
            if set(pairs) != reference_ids:
                raise ValueError(f"Incomplete pair coverage for {condition}")
            for pair, entry in pairs.items():
                if set(entry) != set(TRANSPORTS):
                    raise ValueError(f"Incomplete transports for {condition}, pair {pair}")
                direct, redis = (entry[mode] for mode in TRANSPORTS)
                if {int(direct["order"]), int(redis["order"])} != {0, 1}:
                    raise ValueError(f"Invalid order for {condition}, pair {pair}")
                site_cols = [c for c in direct if c.startswith("dc-") and c.endswith("_kw")]
                for col in ("ack_kw", "observed_kw", "attempts", "calls", *site_cols):
                    if float(direct[col]) != float(redis[col]):
                        raise ValueError(f"Mismatched {col} in {condition}, pair {pair}")
                power = float(direct["ack_kw"]), float(direct["observed_kw"])
                if power != EXPECTED_KW[scenario]:
                    raise ValueError(f"Unexpected modeled outcome in {condition}, pair {pair}: {power}")
    return groups


def summarize(groups):
    rng = np.random.default_rng(BOOTSTRAP_SEED)
    results = []
    for delay, scenario in sorted(groups, key=lambda k: (k[0], SCENARIOS.index(k[1]))):
        pairs = groups[(delay, scenario)]
        direct, redis = (np.array([float(pairs[p][mode]["elapsed_ms"]) for p in sorted(pairs)])
                         for mode in TRANSPORTS)
        # A paired resample draws the same trial IDs for both transports.
        idx = rng.integers(len(direct), size=(BOOTSTRAP_RESAMPLES, len(direct)))
        ratio_samples = np.median(redis[idx], axis=1) / np.median(direct[idx], axis=1)
        diff_samples = np.median((redis - direct)[idx], axis=1)
        ratio_lo, ratio_hi = np.percentile(ratio_samples, [2.5, 97.5])
        diff_lo, diff_hi = np.percentile(diff_samples, [2.5, 97.5])
        results.append(dict(
            remote_rtt_ms=delay, scenario=scenario, n_pairs=len(pairs),
            direct_median_ms=np.median(direct), redis_median_ms=np.median(redis),
            direct_p95_ms=np.percentile(direct, 95), redis_p95_ms=np.percentile(redis, 95),
            ratio_redis_median_over_direct_median=np.median(redis) / np.median(direct),
            ratio_ci95_low=ratio_lo, ratio_ci95_high=ratio_hi,
            median_paired_redis_minus_direct_ms=np.median(redis - direct),
            difference_ci95_low_ms=diff_lo, difference_ci95_high_ms=diff_hi,
            ack_kw=EXPECTED_KW[scenario][0], observed_kw=EXPECTED_KW[scenario][1],
            matched_outcome_pairs=len(pairs),
        ))
    return results


def plot(results, path):
    normal = [r for r in results if r["scenario"] == "normal"]
    colors = {"direct": "#136E71", "redis": "#B45B29"}
    ink = "#193939"
    grey = "#4C6061"
    plt.rcParams.update({"font.family": "DejaVu Sans", "axes.labelcolor": ink, "text.color": ink,
                         "xtick.color": grey, "ytick.color": ink, "svg.fonttype": "none"})
    fig = plt.figure(figsize=(12, 6.65), layout=None)
    fig.patch.set_facecolor("white")
    fig.text(.055, .918, "SwarmFlex latency across three site processes", fontsize=25, weight="bold")
    fig.text(.056, .853, "Normal negotiation and activation on one machine", fontsize=15, color=grey)
    ax = fig.add_axes([.25, .245, .45, .46])
    nums = fig.add_axes([.735, .245, .23, .46], sharey=ax)
    nums.axis("off")
    nums.set_xlim(0, 1)
    ys = np.arange(len(normal))[::-1] * 2.4
    ax.set_ylim(-.9, max(ys) + .9)
    largest = max(r[f"{m}_p95_ms"] for r in normal for m in colors)
    ax.set_xlim(0, largest * 1.08)
    ax.set_axisbelow(True)
    ax.grid(axis="x", color="#DCE4E1", linewidth=.85)
    ax.spines[["top", "left", "right"]].set_visible(False)
    ax.spines["bottom"].set_color("#9EAFAC")
    ax.tick_params(axis="y", left=False, pad=12)
    ax.tick_params(axis="x", labelsize=11)
    ax.set_xlabel("Elapsed time (ms)", fontsize=12, labelpad=8)
    ax.set_yticks(ys, [("No added delay" if r["remote_rtt_ms"] == 0
                         else f"+{r['remote_rtt_ms']:g} ms round trip")
                        for r in normal], fontweight="bold", fontsize=12)
    for col, hd in [(.35, "Median"), (.88, "95th pct.")]:
        nums.text(col, 1.035, hd, transform=nums.transAxes, ha="right", fontsize=12, color=grey)
    for group_y, row in zip(ys, normal):
        for k, offset in (("direct", .29), ("redis", -.29)):
            y = group_y + offset
            med, tail = row[f"{k}_median_ms"], row[f"{k}_p95_ms"]
            ax.barh(y, med, height=.30, color=colors[k], zorder=2)
            ax.plot([med, tail], [y, y], lw=2, color=colors[k])
            ax.scatter([tail], [y], s=34, color=colors[k], zorder=3)
            for col, val in [(.35, med), (.88, tail)]:
                nums.text(col, y, f"{val:.2f} ms", ha="right", va="center", fontsize=13, color=colors[k])
    legend = [Line2D([0], [0], color=colors[k], lw=7) for k in colors]
    fig.legend(legend, TRANSPORTS, loc="upper left", bbox_to_anchor=(.053, .817),
               ncol=2, fontsize=12, frameon=False, handlelength=1.2, borderaxespad=0)
    fig.text(.056, .102, "Bars show medians. Dots show 95th percentiles.", color=grey, fontsize=12)
    fig.text(.056, .055, f"{normal[0]['n_pairs']} pairs per condition. Added delay applies to sites B and C. Site A stays local.",
             color=grey, fontsize=12)
    fig.savefig(path, dpi=205, facecolor="white")
    plt.close(fig)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("directory", type=Path, nargs="?", default=Path(__file__).resolve().parent)
    directory = parser.parse_args().directory
    rows = summarize(load_pairs(directory / "trials.csv"))
    with (directory / "summary.csv").open("w", newline="") as out:
        writer = csv.DictWriter(out, fieldnames=rows[0].keys())
        writer.writeheader()
        writer.writerows(rows)
    plot(rows, directory / "swarmflex-simulated-sites.png")


if __name__ == "__main__":
    main()
