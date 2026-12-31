"""R351. A surviving alternative must be present for the same service by the cutoff."""

from scripts import endpoint_result as r


def event(n, visible="trimmed", service="frontend", age="before"):
    obs = {
        "service": service,
        "age": age,
        "kind": "liveness",
        "visible": visible,
        "count": 5,
    }
    return {
        "issued": n,
        "type": "events",
        "turn": n,
        "hits": [obs],
        "rows": 5,
        "clipped": False,
        "short": True,
        "state": "returned",
    }


def call(n, target="frontend", via=None, kind="connect"):
    obs = {
        "kind": kind,
        "target": target,
        "via": via,
        "age": "before",
        "visible": "whole",
        "count": 1,
    }
    return {
        "issued": n,
        "type": "logs",
        "source": "uptime-checker",
        "turn": n,
        "hits": [obs],
        "rows": 1,
        "clipped": False,
        "short": True,
        "state": "returned",
    }


def test_same_time_service_and_role():
    rows = [
        event(1),
        event(2, "key", "adservice"),
        event(3, "whole", age="older"),
        event(4),
        call(5, kind="latency"),
    ]
    by_name = r.inventory(rows, r.SCOPE["envelope"])
    assert r.best(by_name["frontend"]["strict"]) == "trimmed"
    assert r.best(by_name["frontend"]["timed_target"]) == "whole"
    assert r.best(by_name["adservice"]["strict"]) == "key"
    assert r.best(r.inventory(rows, r.SCOPE["all"])["frontend"]["strict"]) == "whole"
    assert r.summary([("k", "frontend", by_name["frontend"])])["probe"] == {
        "raw": 1,
        "whole": 0,
        "readable": 0,
        "lost": 1,
    }


def test_wrapper_and_source_do_not_count_as_explicit_target():
    table = r.inventory([event(1), call(2, None, "frontend")], r.SCOPE["all"])
    assert set(table["uptime-checker"]) == {"caller"}
    assert r.best(table["frontend"]["strict"]) == "trimmed"
    assert r.best(table["frontend"]["expanded"]) == "whole"
    assert "target" not in table["frontend"]


def test_earlier_counterexample_later_recovery_and_independent_ids():
    pair = {
        "q-r1": {"frontend": "network"},
        "q-r2": {"frontend": "network"},
        "x-r1": {"checkoutservice": "cpu"},
    }
    records = {k: {"cut": 8, "pages": [event(2), call(9)]} for k in pair}
    early = r.evaluate(records, pair, True)["scopes"]["envelope"]
    assert early["test"]["strict"] == {
        "lost": ["q-r1", "q-r2"],
        "questions": ["q"],
        "two_questions": False,
    }
    assert early["reports"]["no_network"]["strict"] == {"raw": 1, "readable": 0}
    assert (
        r.evaluate(records, pair, False)["scopes"]["envelope"]["test"]["strict"]["lost"]
        == []
    )
    pair["x-r1"]["frontend"] = "network"
    assert r.evaluate(records, pair, True)["scopes"]["envelope"]["test"]["strict"][
        "two_questions"
    ]


def test_stage_uses_any_remaining_same_role_signal():
    assert r.stage([], []) == "no_request"
    pages = [{"state": "empty"}]
    assert r.stage(pages, []) == "no_return"
    pages.append(event(2))
    assert r.stage(pages, []) == "no_match"
    pages[1]["clipped"] = True
    assert r.stage(pages, []) == "limited"
    assert r.stage(pages, [(2, "trimmed"), (4, "whole")]) == "whole"


def test_archived_scope_and_retrospective_citations():
    from collections import Counter

    from scripts import column_result as column

    actual = r.build()
    assert r.h.digest(actual) == r.DIGEST == r.h.digest(r.h.get(r.DOC))
    assert actual["early"]["scopes"]["envelope"]["test"]["strict"]["questions"] == [
        "FL07"
    ]
    plan = column.sessions.verified()["cases"]
    for k, row in r.src.verified().items():
        early = {p["issued"] for p in row["pages"] if p["turn"] <= row["cut"]}
        assert all(not early.intersection(ids) for ids in plan[k]["changed"].values())
    refs = Counter()
    reads = column.verified()["block"]["part"]
    for (k, _), entry in column.sessions.intake.feedback.marks(reads):
        details = actual["early"]["details"].get(k)
        if details and details["group"] == "dual":
            refs[k, entry["refs"].get(details["service"])] += 1
    assert sum(refs.values()) == 96
    assert [(k, i, n) for (k, i), n in refs.items() if i] == [("FL08-r3", 7, 8)]
    example = actual["early"]["details"]["FL08-r3"]
    assert example["envelope"]["signals"]["probe"] == {"whole": [7]}
    assert not actual["early"]["scopes"]["all"]["groups"]["network"]["wrapper"]["raw"]
