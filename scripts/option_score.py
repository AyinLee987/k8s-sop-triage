"""R330. Separate candidate recovery on held tickets from raw dispatch decisions."""

from collections import Counter

from triage.redecision import require

OLD = ("first", "plain", "extra")
NEW = ("S", "E")
ORIGINS = OLD + NEW
KNOWN = frozenset(("q001", "q026", "q027"))
REVIEWS = ("generic", "verified")
FLAG_NAMES = (
    "hits",
    "hold",
    "send",
    "wrong_send",
    "order",
    "mention",
    "rule",
    "rule_hold",
    "readers",
    "reader_negative",
    "reader_missing",
    "split",
    "reader_only",
    "rule_only",
    "different_name",
    "confirmed",
    "eligible",
)


def _reader(record):
    """None means missing or split. Two empty strings are an agreed negative."""
    a, b = record["votes"]
    return a if a is not None and a == b else None


def eligible(record):
    if record and record["dispatch"] == "hold":
        name = record["claim"]
        if name and name != record["service"] and _reader(record) == name:
            return name
    return None


def _validate(record, *, review=False):
    if record is None:
        return
    require(record["dispatch"] in ("send", "hold"))
    require(type(record["service"]) is str and record["service"].strip())
    name = record["claim"]
    require(
        name is None
        or (type(name) is str and name.strip() and name != record["service"])
    )
    require(type(record["mention"]) is bool and type(record["order"]) is bool)
    if not review:
        votes = record["votes"]
        require(len(votes) == 2 and all(v is None or type(v) is str for v in votes))


def _flags(record, target):
    """Missing records keep their assigned slots but contribute no affirmative flags."""
    if record is None:
        return {}
    hit = record["service"] == target
    send = record["dispatch"] == "send"
    name = record["claim"]
    agreed = _reader(record)
    return {
        "hits": hit,
        "hold": not send,
        "send": send,
        "wrong_send": send and not hit,
        "order": record["order"],
        "mention": record["mention"],
        "rule": bool(name),
        "rule_hold": bool(name) and not send,
        "readers": bool(agreed),
        "reader_negative": agreed == "",
        "reader_missing": None in record["votes"],
        "split": agreed is None and None not in record["votes"],
        "reader_only": bool(agreed) and not name,
        "rule_only": bool(name) and agreed == "",
        "different_name": bool(agreed and name and agreed != name),
        "confirmed": bool(name and name == agreed),
        "eligible": bool(eligible(record)),
    }


def _history(first, later, key):
    if first is None or later is None:
        return "missing"
    a, b = [_reader(r) if key == "readers" else r[key] for r in (first, later)]
    if key == "readers" and None in (a, b):
        return "unresolved"
    if not a:
        return "new" if b else "neither"
    if not b:
        return "dropped"
    return "repeated" if a == b else "different_name"


def _paired(ids, flags):
    """Assigned S versus E, even when the observed key order differs."""
    pairs = {}
    for k in ids:
        s, e = (flags[k, arm] for arm in NEW)
        pairs[k] = {
            field: (
                "missing"
                if not s or not e
                else "both"
                if s[field] and e[field]
                else "S_only"
                if s[field]
                else "E_only"
                if e[field]
                else "neither"
            )
            for field in (
                "hits",
                "hold",
                "wrong_send",
                "order",
                "mention",
                "rule",
                "readers",
                "eligible",
            )
        }
    return pairs


def _effect(items, method):
    """Only change the service. A missing review always keeps the original answer."""
    before = hits = gain = loss = changed = missing = 0
    gained, lost = set(), set()
    raw = dict.fromkeys(("mention", "rule", "send", "wrong_send", "order"), 0)
    for k, record, target, fix in items:
        if record is None:
            missing += 1
            continue
        old = service = record["service"]
        if method == "rule" and record["dispatch"] == "hold":
            service = record["claim"] or old
        elif method == "direct":
            service = eligible(record) or old
        elif method in REVIEWS:
            reply = fix[method]
            if reply is None:
                missing += 1
            else:
                service = reply["service"]
                raw["mention"] += reply["mention"]
                raw["rule"] += bool(reply["claim"])
                raw["order"] += reply["order"]
                raw["send"] += reply["dispatch"] == "send"
                raw["wrong_send"] += reply["dispatch"] == "send" and service != target
        before += old == target
        hits += service == target
        changed += service != old
        if old != target and service == target:
            gain += 1
            gained.add(k)
        if old == target and service != target:
            loss += 1
            lost.add(k)
    return {
        "n": len(items),
        "before": before,
        "hits": hits,
        "missing": missing,
        "changed": changed,
        "gain": gain,
        "loss": loss,
        "net": hits - before,
        "gain_cases": sorted(gained),
        "loss_cases": sorted(lost),
        "case_net": len(gained) - len(lost),
        **({"raw": raw} if method in REVIEWS else {}),
    }


def _summary(ids, rows, truth, fixes, flags, pairs):
    def pool(origins):
        items = [
            (k, rows[k][a], truth[k]["service"], fixes.get((k, a)))
            for k in ids
            for a in origins
        ]
        selected = [item for item in items if item[3] is not None]
        return {
            "all": {m: _effect(items, m) for m in ("original", "rule", "direct")},
            "selected": {
                m: _effect(selected, m) for m in ("original", "direct", *REVIEWS)
            },
        }

    sources = {}
    for a in ORIGINS:
        values = [flags[k, a] for k in ids]
        sources[a] = {
            "n": len(ids),
            "missing": sum(not v for v in values),
            **{key: sum(v.get(key, False) for v in values) for key in FLAG_NAMES},
            "reviewed": sum((k, a) in fixes for k in ids),
            "from_first": {
                key: dict(
                    Counter(_history(rows[k]["first"], rows[k][a], key) for k in ids)
                )
                for key in ("mention", "claim", "readers")
                if a != "first"
            },
            **pool((a,)),
        }
    return {
        "n": len(ids),
        "sources": sources,
        "paired": {
            field: dict(Counter(pairs[k][field] for k in ids))
            for field in next(iter(pairs.values()))
        },
        "archive": pool(OLD),
        "new": pool(NEW),
    }


def _gate(groups):
    fresh = groups["all"]["new"]
    other = groups["other"]["new"]
    reviews = other["selected"]
    verified = reviews["verified"]
    return {
        "direct": len(other["all"]["direct"]["gain_cases"]) >= 2
        and fresh["all"]["direct"]["loss"] == 0,
        "verified": len(verified["gain_cases"]) >= 2
        and fresh["selected"]["verified"]["loss"] == 0
        and fresh["selected"]["verified"]["raw"]["wrong_send"] == 0
        and verified["case_net"]
        > max(reviews[m]["case_net"] for m in ("generic", "direct")),
    }


def score(rows, truth, fixes):
    require(rows and rows.keys() == truth.keys() and len(fixes) <= 24)
    flags = {}
    ids = sorted(rows)
    for k in ids:
        require(rows[k].keys() == set(ORIGINS))
        for a in ORIGINS:
            record = rows[k][a]
            _validate(record)
            flags[k, a] = _flags(record, truth[k]["service"])
    for key, replies in fixes.items():
        require(key in flags and flags[key].get("eligible"))
        require(replies.keys() == set(REVIEWS))
        for reply in replies.values():
            _validate(reply, review=True)
    pairs = _paired(ids, flags)
    groups = {
        label: _summary(subset, rows, truth, fixes, flags, pairs)
        for label, subset in (
            ("all", ids),
            ("known", [k for k in ids if k in KNOWN]),
            ("other", [k for k in ids if k not in KNOWN]),
        )
    }
    return {**groups, "pairs": pairs, "advance": _gate(groups)}
