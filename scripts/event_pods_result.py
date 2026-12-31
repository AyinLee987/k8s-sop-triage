"""R372. Compare early and delayed names with observed log requests only."""

from scripts import event_pods as plan
from scripts import pod_absence_result as history
from scripts.pod_absence_score import _family

h, need = plan.h, plan.need
DOC = plan.DOC.with_name("EVENT_PODS_MATCH.json")
DIGEST = "55da021dbd63c48c3d0cf7e471e58a7ecd698f4ee7813a1f63387656fbd8312a"
WINDOWS = ("2", "1", "5")
RULES = ("K", "E", "EK")
KEYS = (
    "offered",
    "never",
    "past_only",
    "same_batch_only",
    "identities_many",
    "prior_success",
    "first",
    "repeat",
    "ok",
    "other",
    "scene_first",
    "late_offered",
    "late_first",
    "late_repeat",
    "late_ok",
    "early_only",
)
COUNTS = (
    "first",
    "repeat",
    "ok",
    "other",
    "missing_scene",
    "same_new",
    "later_new",
    "same_repeat",
    "later_repeat",
    "later_ok",
    "later_calls",
    "same_ok",
    "same_calls",
    "full",
    "R_first",
    "R_repeat",
    "R_ok",
    "R_other",
)


def crosswalk(root):
    pages = plan.verified()
    cases = plan.prior.verified()
    links = {}
    for key, stream in plan.prior.archives(root):
        case = cases[key]
        need(h.digest(stream) == case["receipt"] and key not in links)
        shot = plan.earliest(stream)
        need(plan.export(shot) == pages[key])
        names = {}
        for log in case["logs"]:
            c, w, _ = stream[log["n"] - 1]
            need(c["n"] == log["n"] and w["command"][0] == "logs")
            pod = w["command"][1]
            need(names.setdefault(pod, "P" + str(len(names) + 1)) == log["pod"])
        links[key] = (
            {
                f"E{n}": names[p.name]
                for n, p in enumerate(shot.names, 1)
                if p.name in names
            }
            if shot
            else {}
        )
    need(links.keys() == cases.keys())
    return {"plan": plan.DIGEST, "history": history.DIGEST, "links": links}


def _select(item, rule):
    if rule == "K":
        return item["killing"]
    absent = not item["listed"] and item["success_after_table"] is None
    return absent and (rule == "E" or item["killing"])


def scene(page, case, link, labels, window):
    # A cut is the index of the last response in the previous server batch.
    logs = case["logs"]
    need(set(link.values()) <= {row["pod"] for row in logs})
    items = page["items"] if page else []
    need(set(link) <= {i["id"] for i in items} and len(set(link.values())) == len(link))
    end = max(page["pods"], page["events"]) if page else 0
    gaps = case["gaps_ns"]
    need(0 <= end <= len(gaps) == case["calls"])
    counts = dict.fromkeys(COUNTS, 0)
    seen = set()
    start = None
    rows = []
    for row, label in zip(logs, labels, strict=True):
        n = row["n"]
        cut = row["cut"][window]
        need(
            cut
            == max(
                (k for k, g in enumerate(gaps[:n]) if g >= int(window) * 10**9),
                default=0,
            )
        )
        name = row["pod"]
        if label == "missing":
            kind = "repeat" if name in seen else "first"
            seen.add(name)
            if start is None:
                start = n
                counts["missing_scene"] = 1
                counts["full"] = int(case["calls"] == 32)
        else:
            need(label in ("ok", "other"))
            kind = label
        if start and n > start and kind != "other":
            when = "later" if cut >= start else "same"
            counts[when + "_" + ("new" if kind == "first" else kind)] += 1
        if "R" in row["alerts"][window]:
            counts["R_" + kind] += 1
        counts[kind] += 1
        rows.append((n, cut, name, kind))
    if start:
        batch_end = next(
            (k for k, g in enumerate(gaps) if k >= start and g >= int(window) * 10**9),
            len(gaps),
        )
        counts["same_calls"] = batch_end - start
        counts["later_calls"] = len(gaps) - batch_end
    options = {}
    for rule in RULES:
        metric = dict.fromkeys(KEYS, 0)
        ids = []
        hits = []
        for item in items:
            if not _select(item, rule):
                continue
            key = item["id"]
            ids.append(key)
            matched = [r for r in rows if r[2] == link.get(key)]
            metric["offered"] += 1
            metric["identities_many"] += int(item["identities"] > 1)
            metric["prior_success"] += int(
                any(n <= end and k == "ok" for n, _, _, k in matched)
            )
            metric["late_offered"] += int(start is not None)
            if not matched:
                metric["never"] += 1
            elif matched[-1][0] <= end:
                metric["past_only"] += 1
            elif matched[-1][1] < end:
                metric["same_batch_only"] += 1
            for n, cut, _, kind in matched:
                if cut < end:
                    continue
                metric[kind] += 1
                late = start is not None and cut >= start
                if late and kind != "other":
                    metric["late_" + kind] += 1
                if kind == "first":
                    metric["early_only"] += int(not late)
                    metric["scene_first"] += int(start == n)
                    hits.append(n)
        options[rule] = {"names": ids, "hits": sorted(hits), "counts": metric}
    return {
        "counts": counts,
        "first_failure": start,
        "issued": end or None,
        "rules": options,
    }


def _sum(rows, fields):
    return {key: sum(r[key] for r in rows) for key in fields}


def summarize(scenes):
    totals = _sum([x["counts"] for x in scenes.values()], COUNTS)
    totals["sites"] = len(scenes)
    totals["joined"] = sum(bool(x["issued"]) for x in scenes.values())
    totals["later_new_sites"] = sum(
        bool(x["counts"]["later_new"]) for x in scenes.values()
    )
    totals["later_new_families"] = sorted(
        {_family(k) for k, x in scenes.items() if x["counts"]["later_new"]}
    )
    rules = {}
    for r in RULES:
        records = {s: x["rules"][r] for s, x in scenes.items()}
        out = _sum([x["counts"] for x in records.values()], KEYS)
        out["sites"] = sum(bool(x["names"]) for x in records.values())
        out["hit_sites"] = sum(bool(x["hits"]) for x in records.values())
        out["idle_sites"] = sum(
            bool(x["names"]) and not x["hits"] for x in records.values()
        )
        out["families"] = sorted({_family(s) for s, x in records.items() if x["hits"]})
        out["eligible"] = (
            r != "K"
            and len(out["families"]) >= 2
            and out["first"] * 2 >= totals["first"]
            and not out["ok"]
            and out["offered"] <= 2 * out["first"]
        )
        rules[r] = out
    allowed = [r for r in RULES if rules[r]["eligible"]]
    keep = min(
        allowed, key=lambda r: (-rules[r]["first"], rules[r]["offered"]), default=None
    )
    return {"totals": totals, "rules": rules, "keep": keep}


def compare(data):
    pages = plan.verified()
    cases = plan.prior.verified()
    need(data["history"] == history.DIGEST and data["plan"] == plan.DIGEST)
    need(data["links"].keys() == cases.keys())
    history.verified()
    labels = h.get(history.DOC)["outcomes"]
    tables = {}
    for window in WINDOWS:
        rows = {
            key: scene(pages[key], case, data["links"][key], labels[key], window)
            for key, case in cases.items()
        }
        tables[window] = {"sites": rows, "report": summarize(rows)}
    return tables


def verified():
    data = h.get(DOC)
    need(h.digest(data) == DIGEST)
    return compare(data)


if __name__ == "__main__":
    for w, t in verified().items():
        print(w, h.encode(t["report"]))
