from scripts import rank_queue as q


def row(metric="api_cpu", reason=None):
    return {k: {"metric": metric, "reason": reason} for k in q.windows.WINDOWS}


def test_no_name_or_window_shortcuts():
    first = {"service": "api", "dispatch": "send"}
    record = row()
    assert q.signals(first, record)["repeat"]
    assert not q.signals({**first, "dispatch": "hold"}, record)["repeat"]
    assert not q.signals(first, row(reason="missing"))["repeat"]
    record["before"]["metric"] = "api_diskio"
    flags = q.signals(first, record)
    assert flags["after"] and flags["before"] and not flags["repeat"]
    assert not q.signals(first, row("other_cpu"))["repeat"]


def test_priority_preserved_within_trigger_and_overflow():
    initial = {
        k: {"service": "api", "dispatch": "send", "priority": int(k == "b")}
        for k in "abcd"
    }
    pages = {k: row("other_cpu" if k == "b" else "api_cpu") for k in initial}
    result = q.rank(initial, pages, list("dcba"), 2)
    assert result["queues"]["priority"] == ["b", "d"]
    assert result["queues"]["repeat"] == ["d", "c"]
    pages["d"] = pages["c"] = row("other_cpu")
    assert q.rank(initial, pages, list("dcba"), 2)["queues"]["repeat"] == ["a", "b"]


def test_all_archived_policies_spend_equal_budget():
    data = q.verified()
    assert all(len(v) == len(set(v)) == 30 for v in data["queues"].values())
