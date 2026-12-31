"""R396 policy comparison. Pair C1 and C2 with the same replay index only."""

from scripts.cue_timing_score import _flags
from scripts.cue_withdrawal import ACTIONS

SLOTS = ("C1", "C2")
FLAGS = (
    "perfect",
    "hit",
    "unknown",
    "located",
    "approved",
    "right_rejected",
    "right_to_wrong",
    "wrong_pick_rejected",
    "hold_approved",
)


def _require(ok):
    if not ok:
        raise ValueError("invalid withdrawal policy data")


def _both(ids):
    return {j[:-2] for j in ids if j.endswith("C1") and j[:-2] + "C2" in ids}


def _policy(keys, rows, baseline):
    valid = {j for j in keys if rows[j] is not None}
    paired = {j for j in valid if baseline[j] is not None}
    now = {j for j in paired if rows[j]["perfect"]}
    was = {j for j in paired if baseline[j]["perfect"]}

    complete = _both(paired)
    return {
        "n": len(keys),
        "valid": len(valid),
        "missing": sorted(keys - valid),
        "unpaired": sorted(keys - paired),
        **{f: sorted(j for j in valid if rows[j][f]) for f in FLAGS},
        "gain": sorted(now - was),
        "loss": sorted(was - now),
        "both": sorted(_both({j for j in valid if rows[j]["perfect"]})),
        "paired_cases": sorted(complete),
        "stable_gain": sorted((_both(now) - _both(was)) & complete),
        "stable_loss": sorted((_both(was) - _both(now)) & complete),
    }


def _fallback(pages, keys, baseline):
    """If a review picks another service, trust the original send. No step credit."""
    sent = {j for j in keys if pages[j[:-2]]["last"]["dispatch"] == "send"}
    valid = {j for j in sent if baseline[j] is not None}
    right = {j for j in valid if baseline[j]["send_right"]}
    return {
        "n": len(sent),
        "missing": sorted(sent - valid),
        "fallback": sorted(j for j in valid if baseline[j]["differs"]),
        "right": sorted(right),
        "both": sorted(_both(right)),
        "service_rate": len(right) / len(sent) if sent else None,
    }


def score(pages, labels, old, actions, replay):
    """IDs concatenate the case and original C1/C2 slot. Values are sorted lists."""
    _require(pages and pages.keys() <= labels.keys())
    _require(pages.keys() == actions.keys() == old.keys() == replay.keys())
    choices = {}
    rows = {a: {} for a in (*ACTIONS, "selected")}
    for k, page in pages.items():
        _require(set(SLOTS) <= old[k].keys() and actions[k].keys() == set(SLOTS))
        first = {a + i for a in "ABSC" for i in "12"}
        extra = {a + i for a in "ABSC" for i in "3456"} if page["conflict"] else set()
        _require(replay[k].keys() in (first, first | extra))
        for slot in SLOTS:
            j = k + slot
            action = choices[j] = actions[k][slot]
            _require(action is None or action in ACTIONS)
            for policy, arm in ACTIONS.items():
                mark = old[k][slot] if arm is None else replay[k][arm + slot[-1]]
                row = _flags(page, labels[k], mark) if mark is not None else None
                if row is not None and arm is None:
                    last = page["last"]["service"]
                    row.update(
                        differs=mark["pick"] != last, send_right=last == labels[k]
                    )
                rows[policy][j] = row
            rows["selected"][j] = rows[action][j] if action else None

    keys = set(choices)
    counts = {a: sum(x == a for x in choices.values()) for a in ACTIONS}

    def cohort(ids):
        return {a: _policy(ids, r, rows["keep"]) for a, r in rows.items()}

    all_rows = cohort(keys)
    conflict = {j for j in keys if pages[j[:-2]]["conflict"]}
    held = {j for j in keys if pages[j[:-2]]["last"]["dispatch"] == "hold"}
    random = None
    if not any(r["missing"] for r in all_rows.values()):
        # Uniform permutation of the same 24 actions. Each slot has marginal
        # probability count[a]/24, irrespective of the other slot on its ticket.
        random = {
            f: sum(n * len(all_rows[a][f]) for a, n in counts.items()) / len(keys)
            for f in ("gain", "loss", "perfect")
        }
    return {
        "counts": counts,
        "missing_action": sorted(j for j, a in choices.items() if a is None),
        "all": all_rows,
        "conflict": cohort(conflict),
        "held": cohort(held),
        "fallback": _fallback(pages, keys, rows["keep"]),
        "random": random,
    }
