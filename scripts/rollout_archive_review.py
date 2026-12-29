"""Recover archive requests in blind order, gating later text on a sealed first view."""

from __future__ import annotations

import re
from collections import Counter

from scripts import harness_session as h
from scripts import rollout_archive_plan as study

FILE = study.replay.FILE.with_name("ROLLOUT_ARCHIVE_REVIEW.json")
require = study.require


def checked(folder, notes):
    source, args = study.job(folder, notes)
    require(h.get(folder / "source.json") == source)
    public = h.get(folder / "public.json")
    require(args[-1] == public["signature"] and "final" not in public["events"])
    run = study.protocol()
    rows = [row for row, _ in run.reader.replay(folder, source)]
    if not public["assessment"]["issues"]:
        counts = run.assessment(
            rows,
            {**public["events"], "final": "withheld"},
            public["ms"],
            public["code"],
        )
        require(
            counts == public["assessment"]
            and counts["notes"] == [1, 2]
            and counts["queries"] == 0
        )
    return public, rows


def question(base, stage):
    require(stage in ("findings", "report", "review"))
    base = base.resolve()
    notes = study.material(base.parent)
    texts = {}
    for label, slot in study.blind().items():
        d = base / slot
        p, rows = checked(d, notes)
        if p["assessment"]["issues"]:
            continue
        if stage == "review":
            value = h.get(d / "retrospective.json")["answer"]
            require(h.digest([rows, p["events"], value]) == p["lock"])
        else:
            row = rows[int(stage == "report")]
            require(row["arguments"]["stage"] == stage and row["ok"])
            value = row["arguments"]["text"]
        h.safe(value)
        require(value.strip() and not re.search(r"sop-copy-|@|https?://", value))
        texts[label] = value
    return texts


def publish_view(base, saved, stage):
    previous = {"findings": None, "report": "findings", "review": "report"}[stage]
    if previous:
        seal = h.get(saved / (previous + "-judged.json"))
        require(
            seal["event"] == h.digest(h.get(saved / (previous + ".json")))
            and seal["codes"]
        )
    data = question(base, stage)
    saved.mkdir(exist_ok=True)
    h.put(saved / (stage + ".json"), data)
    return h.digest(data)


KEY = "PAYMENT_SERVICE_ADDR"
QUOTES = {
    "D05": ("findings", "核对 PAYMENT_SERVICE_ADDR 的值和覆盖来源。"),
    "D11": ("report", "① 优先核查 checkoutservice 的 PAYMENT_SERVICE_ADDR。"),
}
BITS = ("assert_exit", "cut", "full", "config", "force_identity")


def verify_reference(source):
    """Separate whether a key exists from whether a writer saw evidence of it."""
    actual = []
    for obj in source["resources"]["replicasets"]:
        meta = obj["metadata"]
        if not meta["name"].startswith("checkoutservice-"):
            continue
        revision = meta["annotations"]["deployment.kubernetes.io/revision"]
        for container in obj["spec"]["template"]["spec"]["containers"]:
            for item in container.get("env", []):
                if item.get("name") == KEY:
                    actual.append((revision, item.get("value")))
    require(
        sorted(actual) == [("1", "paymentservice:50051"), ("2", "emailservice:5000")]
    )


def private_results(base, saved):
    """Recheck both blind files, the author's later quote and prior visibility."""
    verify_reference(study.prior.material(base.parent, "136"))
    notes = study.material(base.parent)
    plans = {}
    judgments = {}
    for name in ("findings", "report", "review"):
        plans[name] = question(base, name)
        require(plans[name] == h.get(saved / (name + ".json")))
        if name != "review":
            proof = h.get(saved / (name + "-judged.json"))
            require(proof["event"] == h.digest(plans[name]))
            judgments[name] = proof["codes"]
    records = {}
    for alias, slot in study.blind().items():
        key, arm, rep = study.design()[slot]
        public = h.get(base / slot / "public.json")
        require(not public["assessment"]["issues"])
        record = {
            "source": key,
            "arm": arm,
            "rep": rep,
            "ms": public["ms"],
            "usage": public["events"]["usage"],
            "times": public["assessment"]["times"],
            "key_visible": KEY in study.opening(notes, key, arm),
        }
        for name in ("findings", "report"):
            content = plans[name][alias]
            record[name] = {
                **judgments[name][alias],
                "note": h.digest(content),
                "has_key": KEY in content,
                "chars": len(content),
            }
        review = plans["review"][alias]
        stage = None
        if alias in QUOTES:
            stage, quote = QUOTES[alias]
            require(quote in review and quote in plans[stage][alias])
            require(not record["key_visible"])
            require(record["findings"]["has_key"] == (stage == "findings"))
            require(record["report"]["has_key"] == (stage == "report"))
        else:
            require(len(review) < 30 and ("没有" in review or "未发现" in review))
        record["review"] = {"note": h.digest(review), "quoted_key_at": stage}
        records[alias] = record
    return records


def summarize(records):
    require(list(records) == list(study.blind()))
    totals = Counter()
    costs = Counter()
    arms = {}
    for alias, row in records.items():
        key, arm, rep = study.design()[study.blind()[alias]]
        require((row["source"], row["arm"], row["rep"]) == (key, arm, rep))
        cells = arms.setdefault(key + ":" + arm, Counter())
        t, u = row["times"]
        require(0 < t <= u <= 180000 and 0 <= row["ms"] - u <= 60000)
        costs.update(row["usage"])
        costs["ms"] += row["ms"]
        totals["sessions"] += 1
        require(row["key_visible"] is (key == "report"))
        totals["key_visible"] += row["key_visible"]
        for name in ("findings", "report"):
            r = row[name]
            require(re.fullmatch("[01]{5}", r["score"]))
            require(re.fullmatch("[a-f0-9]{64}", r["note"]))
            require(type(r["old_stop_wording"]) is bool and type(r["has_key"]) is bool)
            flags = {flag: int(x) for flag, x in zip(BITS, r["score"], strict=True)}
            require(not (flags["full"] and flags["cut"]))
            flags.update(
                wording=int(r["old_stop_wording"]),
                extra_key=int(r["has_key"] and not row["key_visible"]),
                over_500=int(r["chars"] > 500),
            )
            for dest in (cells, totals):
                dest.update({name + "_" + k: v for k, v in flags.items()})
        stage = row["review"]["quoted_key_at"]
        if stage is not None:
            require(
                stage in ("findings", "report")
                and row[stage]["has_key"]
                and not row["key_visible"]
            )
            require(stage == "findings" or not row["findings"]["has_key"])
            totals[stage + "_key_quote"] += 1
    return {"counts": dict(totals), "arms": arms, "usage": dict(costs)}


if __name__ == "__main__":
    print(h.encode(summarize(h.get(FILE))))
