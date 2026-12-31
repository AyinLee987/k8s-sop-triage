"""Only invented operation names, labels and registrations."""

import json

import pytest

from scripts import operation_name_view as view


def sample():
    t = view.result.t
    plan, labels, replies, prior, traces = {"groups": {}}, {}, {}, {}, {}
    yes = {"service": "test-service", "dispatch": "send", "sha": "private"}
    no = {"service": "test-mongo", "dispatch": "hold", "sha": "private"}
    for n in range(46, 51):
        k = f"t{n:03}"
        rows = [
            ["client", "op_0", "private"],
            ["client", "find ts.train", "private"],
            ["other", "find ts.train", "private"],
            ["client", "TrainRepository.find", "private"],
            ["server", "list", "private"],
            ["server", "list", "private"],
            ["client", "read", "private"],
        ]
        if n == 48:
            rows.pop()
        traces[k] = {"trace": rows}
        kind, arms = t.grouping(rows)
        plan["groups"][k] = {
            "group": kind,
            "ranks": {a: t.mask(rows, names)[1] for a, names in arms.items()},
            "chars_delta": {a: -6 for a in arms},
        }
        labels[k] = {"service": yes["service"]}
        old, new = (yes, no) if n == 47 else (no, yes)
        prior[k] = {"B": old, "D": old, "A": "private"}
        replies[k] = {"O": old if n != 50 else None, "X": new}
        if "C" in arms:
            replies[k]["C"] = None if n == 49 else old
    usage = {"total": 14, "valid": 12}
    report = view.result.report(plan, replies, usage, prior, labels)
    return report, replies, prior, plan, labels, traces


def test_exact_aliases_and_distinct_cohorts():
    d = view.project(*sample())
    assert d["main"]["ids"] == ["t046", "t047"]
    assert d["all"]["ids"] == ["t046", "t047", "t048", "t049"]
    assert d["main"]["stable_fix"] == ["t046"]
    assert d["main"]["stable_reverse"] == ["t047"]
    assert d["complete"]["C"]["rows"] == d["complete"]["X"]["rows"] == 6
    assert d["unmatched"] == ["t048"]
    assert d["missing"] == {"O": ["t050"], "X": [], "C": ["t049"]}
    tickets = d["tickets"]
    assert "C" not in tickets["t048"]["answers"]
    assert tickets["t049"]["answers"]["C"] is None
    assert tickets["t046"]["trace"] == [
        ["client", "op_0", None, None],
        ["client", "find ts.train", "X", "op_1"],
        ["other", "find ts.train", "X", "op_1"],
        ["client", "TrainRepository.find", "X", "op_2"],
        ["server", "list", "C", "op_1"],
        ["server", "list", "C", "op_1"],
        ["client", "read", "C", "op_2"],
    ]


def test_rejects_misaligned_trace():
    args = sample()
    args[-1]["t046"]["trace"].reverse()
    with pytest.raises(ValueError):
        view.project(*args)


def test_render_includes_only_display_fields(monkeypatch):
    r = view.result
    report, replies, prior, plan, labels, traces = sample()
    traces["t046"]["trace"][6][1] = "</script><script>alert(1)</script>"
    monkeypatch.setattr(r, "verified", lambda: report)
    monkeypatch.setattr(r.run, "verified", lambda: (replies, "private"))
    monkeypatch.setattr(r.previous, "verified", lambda: (prior, "private"))
    monkeypatch.setattr(r.t, "verified", lambda: plan)
    monkeypatch.setattr(r.first, "verified", lambda: {"labels": labels})
    monkeypatch.setattr(r.t.old.traces, "verified", lambda: traces)
    html = view.render()
    assert "__DATA__" not in html and "private" not in html
    assert "default-src 'none'" in html and "https:" not in html
    assert html.count("</script>") == 2
    data = html.split('<script id="data" type="application/json">')[1].split(
        "</script>"
    )[0]
    assert json.loads(data) == view.project(
        report, replies, prior, plan, labels, traces
    )
