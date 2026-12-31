"""R395. Separate incorrect overrides prevented from corrections suppressed."""

from pathlib import Path

from scripts import alert_transfer_result as q
from scripts import burst_order as t
from scripts import first_alert_result as u

h, need = t.h, t.need
DOC = t.DOC.with_name("BURST_ORDER_RESULT.json")
DIGEST = "906ebc98602777fa3adbeb3bf8936959613f3659b1aa35c67834250615ca4b6c"
METHODS = ("first", "two", "last", "start", "emitter", "alias")


def time_of(event, name):
    if name == "start":
        return event["start"][0]["second"]
    return event["finish"][-1 if name == "last" else 0]["second"]


def guard(events, refs, votes, current, method):
    visible = set()
    contaminated = set()
    conflicts = set()
    for k, item in events.items():
        choice = item["choices"][method]
        if not choice or not votes[k]:
            continue
        visible.add(k)
        if time_of(item, method) + refs[k]["delta"] < 0:
            contaminated.add(k)
        if choice != votes[k]:
            conflicts.add(k)
    blocked = sorted(k for k, v in current.items() if v["case"] in conflicts)
    rescued = sorted(
        k
        for k in blocked
        if current[k]["case"] not in contaminated
        and current[k]["last"]["service"]
        == refs[current[k]["case"]]["target"]
        != votes[current[k]["case"]]
    )
    lost = sorted(
        k
        for k in blocked
        if current[k]["last"]["service"]
        != refs[current[k]["case"]]["target"]
        == votes[current[k]["case"]]
    )
    kept = {k: y if k not in conflicts else None for k, y in votes.items()}
    return {
        "visible": sorted(visible),
        "before": sorted(contaminated),
        "flag": sorted(conflicts),
        "affected": blocked,
        "prevented": rescued,
        "lost": lost,
        "prevented_cases": sorted({current[k]["case"] for k in rescued}),
        "lost_cases": sorted({current[k]["case"] for k in lost}),
        "surviving": u.compare(kept, refs, current),
    }


def group(events, packet, refs, current):
    votes = {k: packet[k]["trigger"]["rpc"]["pick"] for k in events}
    details = {name: guard(events, refs, votes, current, name) for name in METHODS}

    def baseline(picks):
        return u.compare(picks, refs, current)

    return {
        "votes": votes,
        "pre_event": [
            k
            for k, e in events.items()
            if e["finish"][0]["second"] + refs[k]["delta"] < 0
        ],
        "current_willing": len(current),
        "eligible_willing": len([v for v in current.values() if v["case"] in events]),
        "before_mapping": baseline(
            {k: packet[k]["trigger"]["emitter"]["pick"] for k in events}
        ),
        "after_mapping": baseline({k: v["mapped"]["pick"] for k, v in events.items()}),
        "aliases": sum(e["aliased"] for e in events.values()),
        "raw_unknown": sum(packet[k]["trigger"]["emitter"]["unknown"] for k in events),
        "fixed_unknown": sum(e["mapped"]["unknown"] for e in events.values()),
        "base": baseline(votes),
        "keep": baseline(dict.fromkeys(events)),
        "guards": details,
    }


def collect():
    events = t.verified()
    cases = t.base.verified()["cases"]
    other = t.transfer.verified()["cases"]
    old = {k: v for k, v in u.reviews.verified()["pages"].items() if v["group"] in "TM"}
    new = {
        k: {"case": k, "last": v["A1"]}
        for k, v in q.d.verified()["rows"].items()
        if v["A1"]["dispatch"] == "send"
    }
    need(len(old) == 41 and len(new) == 85)
    selected = {
        k for k, p in {**cases, **other}.items() if p["trigger"]["first_errors"]
    }
    need(events.keys() == selected)
    data = {}
    for prefix, packet, truth, sent in (
        ("u", cases, u.verified()["labels"], old),
        ("q", other, q.verified()["labels"], new),
    ):
        subset = {k: v for k, v in events.items() if k.startswith(prefix)}
        data[prefix] = group(subset, packet, truth, sent)
    return {"source": [t.DIGEST, q.DIGEST, u.DIGEST], "groups": data}


def verified():
    data = h.get(DOC)
    need(h.digest(data) == DIGEST and data == collect())
    return data["groups"]


def render():
    template = (
        Path(__file__).with_name("burst_order_view.html").read_text(encoding="utf8")
    )
    results = verified()
    truth = {**u.verified()["labels"], **q.verified()["labels"]}
    events = t.verified()
    props = {
        "events": events,
        "labels": {k: truth[k]["target"] for k in events},
        "majority": {k: results[k[0]]["votes"][k] for k in events},
    }
    text = h.encode(props)
    need(template.count("__DATA__") == 1 and "<" not in text)
    return template.replace("__DATA__", text)


if __name__ == "__main__":
    t.DOC.with_suffix(".html").write_text(render(), encoding="utf8", newline="\n")
