"""Synthetic sealed audit tests. The reviewer never sees a retrospective early."""

import json
import time

import pytest

from scripts import incident_blind as blind
from scripts import incident_run as runner
from scripts.harness_session import digest, put

SOURCE = {
    "namespace": "shop",
    "resources": {k: [] for k in runner.reader.view._KINDS},
    "logs": {},
    "ticket": "ticket",
    "start": "2026-01-01T00:00:01Z",
    "cut": "2026-01-01T00:07:00Z",
}


def fixture(root, monkeypatch):
    monkeypatch.setattr(runner, "cli", lambda folder: ["stub"])
    home = root / "review"
    home.mkdir()
    name = root / "actors"
    name.mkdir()
    corpus = root / "input.json"
    put(corpus, SOURCE)
    for label, k in blind.mapping().items():
        folder = name / k
        folder.mkdir()
        if label != "M":
            put(
                folder / "public.json",
                {"assessment": {"issues": ["timeout"]}, "ms": 720001},
            )
            continue
        put(folder / "source.json", SOURCE)
        rows = []
        calls = []
        for i, (tool, args) in enumerate(
            [
                ("inspect", {"command": "pods"}),
                ("handoff", {"stage": "findings", "text": "first handoff"}),
                ("inspect", {"command": "events"}),
                ("handoff", {"stage": "report", "text": "last handoff"}),
            ],
            1,
        ):
            runner.reader.call(
                folder,
                SOURCE,
                rows,
                {"name": tool, "arguments": args},
                time.monotonic_ns() - i * 100_000_000,
            )
            row = rows[-1]
            calls.append(
                {k: row[k] for k in ("tool", "arguments", "ok", "sha256")}
                | {"start": 2 * i - 1, "end": 2 * i, "batch": i}
            )
        answer = "after"
        public = {"calls": calls, "usage": {"input_tokens": 11}, "issues": []}
        put(
            folder / "public.json",
            {
                "events": public,
                "ms": 1200,
                "code": 0,
                "signature": digest(
                    [SOURCE, runner.PROMPT + SOURCE["ticket"], ["stub"]]
                ),
                "lock": digest([rows, public, answer]),
                "assessment": runner.assessment(
                    rows, {**public, "final": answer}, 1200, 0
                ),
            },
        )
        put(folder / "retrospective.json", {"answer": answer})
    return home, corpus, name


def note(quote, source="1"):
    return {
        "M": [
            {
                "class": "other",
                "quote": quote,
                "basis": "check",
                "impact": "limited",
                "source": source,
            }
        ]
    }


def test_phases(tmp_path, monkeypatch):
    home, corpus, name = fixture(tmp_path, monkeypatch)
    with pytest.raises(ValueError):
        blind.export(home, corpus, name, "report")
    assert blind.export(home, corpus, name, "findings") == ["J", "R", "Y"]
    first = home / "findings" / "M"
    assert sorted(p.name for p in first.iterdir()) == [
        "01.txt",
        "calls.json",
        "text.txt",
    ]
    assert (first / "text.txt").read_text() == "first handoff"
    assert "last handoff" not in (first / "calls.json").read_text()
    assert "after" not in (first / "text.txt").read_text()
    assert "after" not in (first / "calls.json").read_text()
    for x in (note("wrong quote"), note("first", "3"), note("first", "1,3")):
        with pytest.raises(ValueError):
            blind.lock(home, "findings", "a", x)
    blind.lock(home, "findings", "a", note("first"))
    with pytest.raises(FileExistsError):
        blind.lock(home, "findings", "a", note("first"))
    with pytest.raises(ValueError):
        blind.export(home, corpus, name, "report")
    blind.lock(home, "findings", "b", {"M": []})
    blind.export(home, corpus, name, "report")
    end = home / "report" / "M"
    assert sorted(p.name for p in end.iterdir()) == ["03.txt", "calls.json", "text.txt"]
    assert (end / "text.txt").read_text() == "last handoff"
    blind.lock(home, "report", "a", note("last", "1,3"))
    with pytest.raises(ValueError):
        blind.open_reviews(home, name)
    blind.lock(home, "report", "b", note("last", "3"))
    assert blind.open_reviews(home, name) == {"M": "after"}
    answer = name / blind.mapping()["M"] / "retrospective.json"
    answer.write_text(json.dumps({"answer": "changed"}))
    with pytest.raises(ValueError):
        blind.open_reviews(home, name)


@pytest.mark.parametrize("target", ["public", "source", "2"])
def test_session_must_match(tmp_path, monkeypatch, target):
    home, corpus, name = fixture(tmp_path, monkeypatch)
    path = name / blind.mapping()["M"] / (target + ".json")
    obj = json.loads(path.read_text())
    if target == "public":
        obj["events"]["calls"][1]["batch"] = 1
    elif target == "source":
        obj["ticket"] = "changed"
    else:
        obj["arguments"]["text"] = "changed"
    path.write_text(json.dumps(obj))
    with pytest.raises(ValueError):
        blind.export(home, corpus, name, "findings")


def test_public_coverage_export(tmp_path, monkeypatch):
    import csv
    import io

    from scripts.incident_page_coverage import export_table

    _, corpus, name = fixture(tmp_path, monkeypatch)
    monkeypatch.setattr(runner, "cli", lambda folder, paged: ["stub"])
    monkeypatch.setattr(runner, "PAGE_HELP", "不传可获得原始结果。")
    secret = name / blind.mapping()["M"] / "retrospective.json"
    secret.write_text("sealed unreadable data")
    out = io.StringIO()
    export_table(corpus, name, out)
    table = out.getvalue()
    data = list(csv.DictReader(table.splitlines()))
    assert [(x["stage"], x["queries"]) for x in data if x["eligible"] == "1"] == [
        ("findings", "1"),
        ("report", "2"),
    ]
    assert len(data) == 5 and all(
        None not in row and None not in row.values() for row in data
    )
    assert all(
        x not in table
        for x in ("first handoff", "last handoff", "sealed", "pods", "demo", "after")
    )
