"""R402. Compare each window against its own metric leader, on the same tickets."""

from itertools import combinations

from scripts.source_disagreement_score import _pick

WINDOWS = ("60", "180", "600")
ARMS = ("start_old", "start_known", "end_old", "end_known", "end_p90")
MAIN = "end_known"
ORIGINAL = frozenset(("q068", "q082", "q090"))


def _changes(keys, before, after, truth):
    changed = sorted(k for k in keys if before[k] != after[k])
    return {
        "changed": changed,
        "gain": [k for k in changed if after[k] == truth[k]],
        "loss": [k for k in changed if before[k] == truth[k]],
    }


def _summary(keys, metric, trace, combined, truth):
    delta = _changes(keys, metric, combined, truth)
    return {
        "n": len(keys),
        "metric": sum(metric[k] == truth[k] for k in keys),
        "trace": sum(trace[k] == truth[k] for k in keys),
        "combined": sum(combined[k] == truth[k] for k in keys),
        "switch": delta["changed"],
        "gain": delta["gain"],
        "loss": delta["loss"],
        "net": len(delta["gain"]) - len(delta["loss"]),
    }


def score(items, labels):
    """Trace alone is descriptive. The combined rule never fills a missing metric."""
    if items.keys() != labels.keys() or any(not v["service"] for v in labels.values()):
        raise ValueError("missing or mismatched ticket labels")
    keys = set(items)
    truth = {k: v["service"] for k, v in labels.items()}
    metrics = {w: {k: items[k][w]["metric"]["pick"] for k in keys} for w in WINDOWS}

    def flips(picks):
        return {
            f"{a}>{b}": _changes(keys, picks[a], picks[b], truth)
            for a, b in combinations(WINDOWS, 2)
        }

    windows = {w: {} for w in WINDOWS}
    common, combined_flips = {}, {}
    subsets = {
        "without_three": keys - ORIGINAL,
        "without_loss": {k for k in keys if labels[k]["fault"] != "loss"},
    }
    sensitivity = {name: {} for name in subsets}
    for arm in ARMS:
        traces, combined = {}, {}
        shared = keys.copy()
        for w, metric in metrics.items():
            traces[w] = {k: items[k][w]["trace"][arm]["pick"] for k in keys}
            trace = traces[w]
            conflicts = {
                k for k in keys if metric[k] and trace[k] and metric[k] != trace[k]
            }
            shared &= conflicts
            combined[w] = metric.copy()
            abstain = []
            for k in sorted(conflicts):
                row = items[k][w]
                vote = _pick(row["metric"], row["trace"][arm], "second")
                if vote is None:
                    abstain.append(k)
                else:
                    combined[w][k] = vote
            picks = metric, trace, combined[w], truth
            conflict = _summary(conflicts, *picks)
            windows[w][arm] = {
                **_summary(keys, *picks),
                "conflict": {
                    "ids": sorted(conflicts),
                    **{
                        name: conflict[name]
                        for name in ("n", "metric", "trace", "combined")
                    },
                },
                "abstain": abstain,
                "no_metric": sorted(k for k in keys if not metric[k]),
                "no_trace": sorted(k for k in keys if not trace[k]),
            }
            if arm == MAIN:
                for name, subset in subsets.items():
                    sensitivity[name][w] = _summary(subset, *picks)
        common[arm] = {
            "ids": sorted(shared),
            "windows": {
                w: _summary(shared, metrics[w], traces[w], combined[w], truth)
                for w in WINDOWS
            },
        }
        combined_flips[arm] = flips(combined)

    gate = {
        "gain_60": windows["60"][MAIN]["net"] > 0,
        "gain_180": windows["180"][MAIN]["net"] > 0,
        "no_loss_180": not windows["180"][MAIN]["loss"],
        "new_gain_180": sensitivity["without_three"]["180"]["net"] > 0,
    }
    return {
        "windows": windows,
        "common": common,
        "flips": {"metric": flips(metrics), "combined": combined_flips},
        "sensitivity": sensitivity,
        "gate": gate,
        "passed": all(gate.values()),
    }
