"""R392. Separate absence, timing, votes and dispatch consequences on the RE2 packet."""

from collections import Counter

from scripts import alert_transfer as t
from scripts import dispatch_archive as d
from scripts import first_alert_result as a

h, need = t.h, t.need
DOC = t.DOC.with_name("ALERT_TRANSFER_RESULT.json")
DIGEST = "50f03bba19e012363d603adb1c271f3bfcccd675b218d65d4f2357dec87cacea"
METHODS = ("rpc", "emitter", "traffic")


def labels(clock):
    need(t.verified()["clock"] == h.digest(clock))
    rows = t.index(t.Reader(), ["inject_time", "root_cause_service", "fault"])
    return {
        k: {
            "delta": clock[k] - r["inject_time"] if clock[k] is not None else None,
            "target": r["root_cause_service"],
            "fault": r["fault"],
        }
        for k, r in rows.items()
    }


def group(cases, truth, sent):
    times = {k: a.timing(v, truth[k]["delta"]) for k, v in cases.items()}
    triggers = {k: v["trigger"] for k, v in cases.items() if times[k] != "none"}
    shortlist = {
        k
        for k, r in triggers.items()
        if times[k] != "early" and all(r[m]["pick"] for m in METHODS)
    }
    rankings = {}
    common = {}
    for name in METHODS:
        picks = {k: p["trigger"][name]["pick"] for k, p in cases.items()}
        rankings[name] = {
            **a.compare(picks, truth, sent),
            "ties": sorted(k for k, p in triggers.items() if p[name]["tie"]),
            "no_votes": sorted(k for k, p in triggers.items() if not p[name]["votes"]),
            "unknown": sorted(k for k, p in triggers.items() if p[name]["unknown"]),
        }
        common[name] = a.compare({k: picks[k] for k in shortlist}, truth, sent)
    return {
        "n": len(cases),
        "alerts": dict(sorted(Counter(times.values()).items())),
        "any_errors": sum(bool(p["trigger"]["errors"]) for p in cases.values()),
        "any_status": sum(
            p["trigger"]["missing"] < p["trigger"]["n"] for p in cases.values()
        ),
        "sent": len(sent.keys() & cases.keys()),
        "prior_errors": sorted(
            k
            for k in sent.keys() & cases.keys()
            if sent[k]["last"]["service"] != truth[k]["target"]
        ),
        "all": rankings,
        "common_cases": sorted(shortlist),
        "common": common,
    }


def report(truth):
    cases = t.verified()["cases"]
    prior = d.truth()
    need(cases.keys() == truth.keys() == prior.keys())
    need(
        all(
            prior[k] == {"service": v["target"], "fault": v["fault"]}
            for k, v in truth.items()
        )
    )
    records = d.verified()["rows"]
    sent = {
        k: {"case": k, "last": r["A1"]}
        for k, r in records.items()
        if r["A1"]["dispatch"] == "send"
    }
    all_rows = group(cases, truth, sent)
    faults = {
        name: group(
            {k: row for k, row in cases.items() if truth[k]["fault"] == name},
            truth,
            sent,
        )
        for name in sorted({v["fault"] for v in truth.values()})
    }
    primary = all_rows["all"]["rpc"]
    passed = (
        sum(bool(v["all"]["rpc"]["gains"]) for v in faults.values()) >= 2
        and not primary["losses"]
        and all(
            len(primary["hit"]) > len(all_rows["all"][m]["hit"])
            for m in ("emitter", "traffic")
        )
    )
    return {
        "source": [t.DIGEST, d.DIGEST, d.old.DIGEST],
        "labels": truth,
        "total": all_rows,
        "groups": faults,
        "passed": passed,
    }


def verified():
    data = h.get(DOC)
    need(h.digest(data) == DIGEST and data == report(data["labels"]))
    return data


if __name__ == "__main__":
    out = verified()
    print(h.encode(out["total"]))
