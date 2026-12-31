"""R368. Compare same-report judgments with variation between two rewrites."""

from collections import defaultdict
from fractions import Fraction
from itertools import combinations

from scripts import handoff_accept_score as accept
from scripts import judge_joint as joint
from scripts import judge_overlap as archive
from scripts import skip_review_result as previous

h, need = archive.h, archive.need
DOC = archive.DOC.with_name("JUDGE_OVERLAP.json")
DIGEST = "f71bce50b73d90935bb07b52d472b6f989b7e4802b3927ad346139f0a42a0a30"
ARMS = ("keep", "all", "T", "U", "C")
CONTRASTS = [(b, a) for a, b in combinations(ARMS, 2)]
FACTORS = [("B", "A"), ("P", "B"), ("T", "B"), ("G", "P"), ("G", "T")]


def ballot(site, raw):
    truth = archive.v4._truth(archive.label(site))
    credit = [
        p == "对" and (m == "对" or (not c["decidable"] and m == "如实未定"))
        for (p, m), c in zip(raw["causes"], truth, strict=True)
    ]
    need(raw["success"] == (all(credit) and not raw["extra"]))
    return {k: raw[k] for k in ("success", "strict", "extra")} | {"credit": credit}


def conflicts(data):
    names = ("success", "strict", "position", "mechanism", "ungraded", "extra")
    diffs = {}
    for key, record in data.items():
        a, b = record["votes"]
        if a == b:
            continue
        rows = list(zip(a["causes"], b["causes"], strict=True))
        changes = {f: a[f] != b[f] for f in ("success", "strict", "extra")}
        changes.update(
            position=any(p != q for (p, _), (q, _) in rows),
            mechanism=any(x != y and "-" not in (x, y) for (_, x), (_, y) in rows),
            ungraded=any((x == "-") != (y == "-") for (_, x), (_, y) in rows),
        )
        diffs[key] = [f for f in names if changes[f]]
    return {
        "reports": len(data),
        "unique": len({v["input"] for v in data.values()}),
        "sites": len({k.split("/")[0] for k in data}),
        "split": diffs,
        "counts": {f: sum(f in items for items in diffs.values()) for f in names},
    }


def shared_inputs(data):
    aliases = defaultdict(list)
    for k, record in data.items():
        aliases[record["input"]].append(k)
    out = []
    for keys in aliases.values():
        if len(keys) > 1:
            votes = [v for k in keys for v in data[k]["votes"]]
            out.append({"keys": keys, "all_equal": all(v == votes[0] for v in votes)})
    return out


def old_plan():
    rows = accept.verified()["G"]["rows"]
    records = previous.s.verified()
    need(records.keys() == rows.keys())
    selected = {}
    weights = dict.fromkeys(rows, Fraction(0))
    eligible = {k for k, r in records.items() if r["send"]["U"]}
    chosen = {k for k, r in records.items() if r["send"]["C"]}
    need(chosen <= eligible)
    for directional in (True, False):
        group = {k for k in eligible if bool(records[k]["direction"]) == directional}
        for k in group:
            weights[k] = Fraction(len(group & chosen), len(group))
    for k, r in records.items():
        plan = rows[k]["plan"]
        need(r["arm"] == plan["actual"])
        take = plan["take"]
        selected[k] = {
            "keep": take["keep"],
            "all": take["all"],
            "T": take["T"],
            "U": take["T"] if k in eligible else take["keep"],
            "C": take["T"] if k in chosen else take["keep"],
        }
        need(selected[k]["U"] == take["T"])
    return {k: r["arm"] for k, r in records.items()}, selected, weights


def strategies(arms, selection):
    plans = {}
    for k, use in selection.items():
        plans[k] = {
            a: [
                f"{arms[k]}/{i}" if flag else "original/1"
                for i, flag in enumerate(flags, 1)
            ]
            for a, flags in use.items()
        }
        need(plans[k]["keep"] == ["original/1", "original/1"])
        need(use["all"] == [arms[k] is not None] * 2)
    return plans


def prepare(data, plans):
    sites, papers, used = {}, {}, set()
    for site, take in sorted(plans.items()):
        names = sorted({p for pair in take.values() for p in pair})
        ballots = {}
        for name in names:
            key = f"{site}/{name}"
            row = papers[key] = data[key]
            # A cross-cohort repeat keeps the original two ballots of each study.
            need(row["input"] not in used)
            used.add(row["input"])
            ballots[name] = [ballot(site, v) for v in row["votes"]]
        sites[site] = {"take": take, "ballots": ballots}
    return sites, papers


def original_rule(sites, metric):
    """Count two yes votes. Record one yes/one no separately, never infer a loss."""
    out = {}
    for arm in sorted(next(iter(sites.values()))["take"]):
        counts = [0, 0]
        stable, changed, undecided = [], [], []
        for k, site in sites.items():
            names = site["take"][arm]
            pair = [sum(v[metric] for v in site["ballots"][name]) for name in names]
            for i, value in enumerate(pair):
                counts[i] += value == 2
            if pair == [2, 2]:
                stable.append(k)
            if 1 in pair:
                undecided.append(k)
            elif pair[0] != pair[1]:
                changed.append(k)
        out[arm] = {
            "by_copy": counts,
            "stable": stable,
            "different": changed,
            "undecided": undecided,
        }
    return out


def study(data, plans, contrasts, weights=None):
    sites, papers = prepare(data, plans)
    result = joint.analyze(sites, contrasts, weights)
    for m in joint.METRICS:
        result[m]["original"] = original_rule(sites, m)
    return {"selected": conflicts(papers), **result}


def verify_history(result):
    ref = previous.verified()
    baseline = result["success"]["original"]
    for arm in ARMS:
        group = "full" if arm in ("T", "all") else arm
        expected = ref["groups"][group]["all" if arm == "all" else "T"]
        need(baseline[arm]["stable"] == sorted(expected["passed"]))
        need(baseline[arm]["by_copy"] == expected["copies"])


def replay():
    data = archive.verified()
    historical = {k: v for k, v in data.items() if k[:3] in archive.historical.STUDIES}
    arms, flags, weights = old_plan()
    main = study(historical, strategies(arms, flags), CONTRASTS, weights)
    verify_history(main)
    live = archive.live.verified()["groups"]
    extra_flags = {
        "365-" + case: {a: live[a]["take"][case] for a in ARMS}
        for case in live["keep"]["take"]
    }
    extra = study(
        data, strategies(dict.fromkeys(extra_flags, "G"), extra_flags), CONTRASTS
    )
    for arm in ARMS:
        need(
            extra["success"]["original"][arm]["stable"]
            == sorted("365-" + k for k in live[arm]["stable"])
        )
    mail = archive.mail.verified()["groups"]
    take = {a: [f"{a}/1", f"{a}/2"] for a in mail}
    take["keep"] = ["original/1", "original/1"]
    factor = study(data, {"367-FV07": take}, FACTORS)
    for arm in mail:
        for m in joint.METRICS:
            need(sum(factor[m]["original"][arm]["by_copy"]) == mail[arm]["counts"][m])
    need(
        len(data)
        == len(historical)
        + extra["selected"]["reports"]
        + factor["selected"]["reports"]
    )
    return {
        "inputs": archive.DIGEST,
        "all": conflicts(data),
        "repeated": shared_inputs(data),
        "historical": conflicts(historical),
        "main": main,
        "live": extra,
        "mail": factor,
    }


def verified():
    data = h.get(DOC)
    need(h.digest(data) == DIGEST and replay() == data)
    return data


if __name__ == "__main__":
    results = verified()
    print(results["all"])
    for cohort in ("main", "live", "mail"):
        for m in joint.METRICS:
            print(
                cohort,
                m,
                {
                    k: (v["stable"], v["total"])
                    for k, v in results[cohort][m]["groups"].items()
                },
            )
