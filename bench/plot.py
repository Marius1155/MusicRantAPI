"""Draw the thesis figures from the per-scale result JSONs.

  python bench/plot.py

Produces (in bench/results/):
  latency_vs_scale.png  - p50 & p95 feed latency, naive vs warm, log-log
  queries_vs_scale.png  - SQL round-trips per feed, naive vs warm
  speedup_vs_scale.png  - warm-vs-naive speedup as the dataset grows
and prints the summary table.
"""
from __future__ import annotations

import json
from pathlib import Path

import matplotlib
matplotlib.use("Agg")
import matplotlib.pyplot as plt

RESULTS = Path(__file__).parent / "results"

NAIVE_C, WARM_C = "#c0392b", "#27ae60"

STAGES = [
    "in_primary", "in_celebrity", "affinity_authored", "network_likes",
    "disc_seed", "disc_similar", "disc_hotreviews", "global",
    "hydrate", "filter", "rank", "diversify",
]


def load() -> list[dict]:
    data = [json.loads(p.read_text()) for p in RESULTS.glob("scale_*.json")]
    return sorted(data, key=lambda d: d["scale"])


def stage_chart():
    """Stacked-bar stage breakdown per scale, naive vs warm (independent y-axes so each
    arm's composition is visible). Reads results/stages_*.json."""
    files = sorted(RESULTS.glob("stages_*.json"), key=lambda p: json.loads(p.read_text())["scale"])
    if not files:
        return
    data = [json.loads(p.read_text()) for p in files]
    scales = [d["scale"] for d in data]
    xlabels = [f"{s:,}" for s in scales]
    cmap = plt.get_cmap("tab20")
    colors = {s: cmap(i / len(STAGES)) for i, s in enumerate(STAGES)}

    fig, axes = plt.subplots(1, 2, figsize=(13, 6))
    for ax, arm in zip(axes, ("naive", "warm")):
        bottom = [0.0] * len(scales)
        for s in STAGES:
            vals = [d[arm].get(s, 0.0) for d in data]
            ax.bar(xlabels, vals, bottom=bottom, label=s, color=colors[s])
            bottom = [b + v for b, v in zip(bottom, vals)]
        ax.set_title(f"{arm} arm — stage breakdown")
        ax.set_xlabel("users"); ax.set_ylabel("median latency per stage [ms]")
        ax.grid(True, axis="y", alpha=.3)
    axes[1].legend(loc="upper left", fontsize=8, ncol=1)
    fig.suptitle("Where feed-generation time goes (per stage)")
    fig.tight_layout()
    fig.savefig(RESULTS / "stage_breakdown.png", dpi=140)

    # text table per scale
    for d in data:
        print(f"\n  stage breakdown @ {d['scale']:,} users   (median ms)")
        print(f"  {'stage':18} {'naive':>9} {'warm':>9}")
        for s in STAGES:
            print(f"  {s:18} {d['naive'].get(s,0):>9.1f} {d['warm'].get(s,0):>9.1f}")
        print(f"  {'TOTAL':18} {sum(d['naive'].values()):>9.1f} {sum(d['warm'].values()):>9.1f}")


def loadtest_charts():
    """Throughput / tail-latency / DB-CPU vs concurrency, from results/load_*.json.
    The fan-out proof: naive plateaus + burns DB CPU; warm scales + spares the DB."""
    files = sorted(RESULTS.glob("load_*.json"), key=lambda p: json.loads(p.read_text())["scale"])
    if not files:
        return
    for p in files:
        d = json.loads(p.read_text())
        scale = d["scale"]
        styles = {  # (color, linestyle, marker)
            ("isolated", "naive"): (NAIVE_C, "-", "o"),
            ("isolated", "warm"): (WARM_C, "-", "s"),
            ("full", "naive"): (NAIVE_C, "--", "o"),
            ("full", "warm"): (WARM_C, "--", "s"),
        }
        fig, axes = plt.subplots(3, 1, figsize=(8, 15))
        for (exp, arm), (c, ls, mk) in styles.items():
            series = d[exp][arm]
            C = [s["C"] for s in series]
            lbl = f"{exp}/{arm}"
            axes[0].plot(C, [s["throughput"] for s in series], ls, color=c, marker=mk, label=lbl)
            axes[1].plot(C, [s["p99"] for s in series], ls, color=c, marker=mk, label=lbl)
            axes[2].plot(C, [s["db_cpu_per_feed_ms"] for s in series], ls, color=c, marker=mk, label=lbl)
        axes[0].set_title("Throughput vs concurrency"); axes[0].set_ylabel("feeds / sec")
        axes[1].set_title("Tail latency (p99) vs concurrency"); axes[1].set_ylabel("p99 [ms]"); axes[1].set_yscale("log")
        axes[2].set_title("Postgres CPU-time per feed"); axes[2].set_ylabel("DB CPU [ms/feed]")
        for ax in axes:
            ax.set_xlabel("concurrent requests"); ax.grid(True, alpha=.3); ax.legend(fontsize=8)
        fig.suptitle(f"DB strain & throughput under load @ {scale:,} users", fontsize=14)
        fig.tight_layout(rect=[0, 0, 1, 0.97]); fig.savefig(RESULTS / f"loadtest_{scale}.png", dpi=140)

        # table
        print(f"\n  load test @ {scale:,} users (max C={C[-1]}):")
        for (exp, arm) in styles:
            s = d[exp][arm][-1]
            print(f"    {exp:8} {arm:5}: {s['throughput']:>8.0f} feeds/s | p99 {s['p99']:>8.1f}ms "
                  f"| {s['db_cpu_per_feed_ms']:>6.2f}ms DB-CPU/feed")


def main():
    data = load()
    if not data:
        print("no results yet — run benchmark.py first")
        return
    scales = [d["scale"] for d in data]

    # summary table
    print(f"\n{'scale':>10} {'naive p50':>11} {'warm p50':>11} {'naive p95':>11} "
          f"{'warm p95':>11} {'speedup':>8} {'overlap':>8} {'q n/w':>9}")
    for d in data:
        print(f"{d['scale']:>10,} {d['naive']['p50']:>9.1f}ms {d['warm']['p50']:>9.1f}ms "
              f"{d['naive']['p95']:>9.1f}ms {d['warm']['p95']:>9.1f}ms "
              f"{d['speedup_p50']:>7.1f}x {d.get('feed_overlap',0)*100:>6.0f}% "
              f"{d['naive']['q_mean']:>3.0f}/{d['warm']['q_mean']:<.0f}")

    # 1) latency vs scale (log-log)
    fig, ax = plt.subplots(figsize=(7, 5))
    ax.plot(scales, [d["naive"]["p50"] for d in data], "o-", color=NAIVE_C, label="naive p50")
    ax.plot(scales, [d["naive"]["p95"] for d in data], "o--", color=NAIVE_C, alpha=.5, label="naive p95")
    ax.plot(scales, [d["warm"]["p50"] for d in data], "s-", color=WARM_C, label="warm p50")
    ax.plot(scales, [d["warm"]["p95"] for d in data], "s--", color=WARM_C, alpha=.5, label="warm p95")
    ax.set_xscale("log"); ax.set_yscale("log")
    ax.set_xlabel("users (log)"); ax.set_ylabel("feed-generation latency [ms] (log)")
    ax.set_title("Feed generation: naive (pure SQL) vs warm (cached)")
    ax.grid(True, which="both", alpha=.3); ax.legend()
    fig.tight_layout(); fig.savefig(RESULTS / "latency_vs_scale.png", dpi=140)

    # 2) queries per feed
    fig, ax = plt.subplots(figsize=(7, 5))
    ax.plot(scales, [d["naive"]["q_mean"] for d in data], "o-", color=NAIVE_C, label="naive")
    ax.plot(scales, [d["warm"]["q_mean"] for d in data], "s-", color=WARM_C, label="warm")
    ax.set_xscale("log")
    ax.set_xlabel("users (log)"); ax.set_ylabel("SQL round-trips per feed")
    ax.set_title("Database round-trips per feed")
    ax.grid(True, alpha=.3); ax.legend()
    fig.tight_layout(); fig.savefig(RESULTS / "queries_vs_scale.png", dpi=140)

    # 3) speedup vs scale
    fig, ax = plt.subplots(figsize=(7, 5))
    ax.plot(scales, [d["speedup_p50"] for d in data], "o-", color="#2c3e50", label="p50")
    ax.plot(scales, [d["speedup_p95"] for d in data], "s--", color="#2c3e50", alpha=.6, label="p95")
    ax.axhline(1.0, color="gray", ls=":", lw=1)
    ax.set_xscale("log")
    ax.set_xlabel("users (log)"); ax.set_ylabel("speedup (naive / warm)")
    ax.set_title("Cache speedup grows with scale")
    ax.grid(True, alpha=.3); ax.legend()
    fig.tight_layout(); fig.savefig(RESULTS / "speedup_vs_scale.png", dpi=140)

    stage_chart()
    loadtest_charts()
    print(f"\nfigures written to {RESULTS}/")


if __name__ == "__main__":
    main()
