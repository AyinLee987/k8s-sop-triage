"""R324. Evaluate locked suggestions separately from historical and later blinded votes."""

from collections import Counter
from fractions import Fraction
from statistics import median

from scripts import quota_signal as signal
from scripts import second_handoff_score as transfer

h, require = signal.h, signal.require
source = signal.source
target = source.logs
DOC = signal.DOC.with_name("QUOTA_SIGNAL_SCORE.json")
DIGEST = "e8593685625b050b33c7ddb768525e31493735f16a189db105f5593766ff2d83"
KNOWN = ("FL04-r2", "FL08-r3", "FV02-r1", "FV02-r3", "FV07-r2", "FV07-r3")
READBACK = {
    "42": "dc1179e35c64dbb8a49f018c97154f959aa5ef76dbc33621b7a42b08531740c6",
    "91": "3f79d5d8dc2160f8e79923d2e830436167f8352dc5d350dd779563a3c5328f88",
    "92": "78642c161f03f817f03762de25fc81c03b677af87c4bd8ba2fe7987903469232",
    "100": "a52cc16c4b437e958cbdb720e14c22d0398fc7775ab8fd502f39fb9c4bf772f9",
    "102": "cc90bb0d6d8f0f04e08a8108f766e41e95255ea53a16aa093ac31b530ca239d4",
}


def audit_example():
    """Post hoc manual readback only. Keep private lines out of the public data."""
    (raw,) = [
        raw
        for _, items in source.priority.inputs()
        for k, raw in items
        if k == "FL08-r1"
    ]
    lines = raw["result"].splitlines()
    require({n: h.digest(lines[int(n) - 1]) for n in READBACK} == READBACK)
    reviewed = transfer.verified()["B"]["rows"]["FL08-r1"]["old"]
    require(
        reviewed["extra"] == [1, 1]
        and [item["credit"] for item in reviewed["causes"]] == ["no", "yes"]
    )
    return {"id": "FL08-r1", "anchors": READBACK, "extras": reviewed["extra"]}


def read():
    original = target.grades.verified()
    require(h.digest(target.grades.recover()) == target.grades.DIGEST)
    regrade = transfer.verified()
    out = {}
    for group in ("pilot", "learn"):
        grade = target.grades.grading
        votes, key = grade.load(
            grade.REPO / "results" / "grading" / ("v4-" + group) / "grades_final.json"
        )
        for code, row in votes.items():
            case = grade.question(code)
            name = f"{case}-r{key[code]['repeat']}"
            require(
                name not in out
                and row["pass"] == original[group]["cases"][name]["pass"]
            )
            labels = target.answer(case, row)
            truth = target.history_regrade._truth(case)
            cpu = [
                (i, r["object"]["name"])
                for i, r in enumerate(truth)
                if r["mechanism"] == "cpu"
            ]
            require(len(cpu) <= 1)
            service = issue = None
            if cpu:
                ((index, service),) = cpu
                (issue,) = [k for k, objects in labels.items() if service in objects]
            later = {}
            for arm, x in regrade.items():
                r = x["rows"].get(name)
                if r:
                    later[arm] = [
                        [v["success"], v["causes"][index]["credit"] if cpu else None]
                        for v in [r["old"], *r["revisions"]]
                    ]
            out[name] = {
                "service": service,
                "issue": issue,
                "pass": row["pass"],
                "regrade": later,
            }
    return dict(sorted(out.items()))


def compare(data, selection, truth, mode):
    require(data.keys() == selection.keys() == truth.keys() and mode in signal.MODES)
    out = {}
    for name, d in data.items():
        policy = selection[name]["choices"][mode]
        label = truth[name]
        actual = label["service"]
        if policy is None or not policy["selected"]:
            out[name] = {"status": "tie" if policy and policy["names"] else "absent"}
            continue
        target = policy["selected"]
        t = policy["visible"]
        pool = policy["pool"]
        log = [n for n, s in d["queries"] if n >= t and s == target]
        metric = policy["evidence"].get("metric") if policy["evidence"] else None
        leaders = policy["top"]
        best = leaders[0] if len(leaders) == 1 else None
        notice = {
            "status": "correct_target"
            if target == actual
            else "other"
            if actual
            else "not_cpu",
            "selected": target,
            "time": t,
            "remaining": d["turns"] - t,
            "later_log": min(log, default=None),
            "pool": len(pool),
            "eligible": target in pool,
            "top_issued": best is not None,
            "top_hit": best is not None and best == actual,
            "random": str(Fraction(1, len(pool))) if actual in pool else "0",
            "known": name in KNOWN and actual == target,
            "missed": target == actual and label["issue"] != "correct",
            "periods": metric[2] if metric else None,
        }
        require(notice["remaining"] >= 0)
        out[name] = notice
    return out


def total(rows):
    def hist(values):
        return dict(sorted(Counter(values).items()))

    selected = {k: v for k, v in rows.items() if "selected" in v}
    fired = list(selected.values())
    periods = [r["periods"] for r in fired if r["periods"] is not None]

    def limits(vals):
        return [min(vals), median(vals), max(vals)] if vals else []

    return {
        "statuses": hist(r["status"] for r in rows.values()),
        "targeted": len(fired),
        "times": limits([r["time"] for r in fired]),
        "left": limits([r["remaining"] for r in fired]),
        "periods": limits(periods),
        "count": {
            key: sum(x[key] for x in fired)
            for key in ("top_hit", "top_issued", "eligible", "known", "missed")
        },
        "followed": sum(x["later_log"] is not None for x in fired),
        "pool": limits([r["pool"] for r in fired]),
        "random": str(sum(Fraction(x["random"]) for x in fired)),
        "new_early_missed": [
            k
            for k, v in selected.items()
            if v["missed"] and v["remaining"] and not v["known"]
        ],
    }


def outcomes(data, selection, truth):
    modes = {}
    for mode in signal.MODES:
        rows = compare(data, selection, truth, mode)
        modes[mode] = {"summary": total(rows), "rows": rows}
    paired = modes["paired"]["rows"]
    groups = {}
    for name in sorted(truth):
        x = truth[name]
        question = name[:4]
        bucket = groups.setdefault(
            question,
            {
                "cpu": x["service"],
                "known": [],
                "missed": [],
                "alerted": [],
                "later": {},
            },
        )
        require(bucket["cpu"] == x["service"])
        if x["service"] and x["issue"] != "correct":
            bucket["missed"].append(name)
        if paired[name].get("known"):
            bucket["known"].append(name)
        if "selected" in paired[name]:
            bucket["alerted"].append(name)
        for arm, marks in x["regrade"].items():
            entry = bucket["later"].setdefault(
                arm, {"unresolved": [], "early": [], "early_cpu_missing": []}
            )
            if all(pass_ == "no" for pass_, _ in marks):
                entry["unresolved"].append(name)
                if (
                    paired[name]["status"] == "correct_target"
                    and paired[name]["remaining"]
                ):
                    entry["early"].append(name)
                    if marks[0][1] == "no":
                        entry["early_cpu_missing"].append(name)
    return {"groups": groups, "modes": modes}


def replay():
    data = source.verified()
    suggestions = signal.verified()
    truth = read()
    return {
        "sources": [
            source.DIGEST,
            signal.DIGEST,
            target.grades.DIGEST,
            transfer.DIGEST,
        ],
        "truth": truth,
        "readback": audit_example(),
        "results": outcomes(data, suggestions, truth),
    }


def verified():
    x = h.get(DOC)
    require(
        h.digest(x) == DIGEST
        and x["results"] == outcomes(source.verified(), signal.verified(), x["truth"])
    )
    require(
        x["sources"]
        == [source.DIGEST, signal.DIGEST, target.grades.DIGEST, transfer.DIGEST]
    )
    require(x["readback"]["anchors"] == READBACK)
    return x


if __name__ == "__main__":
    for name, mode in verified()["results"]["modes"].items():
        print(name, mode["summary"])
