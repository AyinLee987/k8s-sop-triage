import pytest

from scripts import combined_grades as g


def trial(first=2, exact=True, length=1):
    return {
        "versions": ["a", "b", "c", "z" * length],
        "memo": "secret",
        "issues": [{"first": first, "quote": "b", "exact": exact, "reason": "why"}],
    }


def vote(d1="O00", d2="W10", d3="F11", final="F11", quote="W00", reason="R"):
    return [d1, d2, d3, final], [quote], [reason]


def outcome(answer=None, u=None, v=None, topic="R"):
    return dict(
        zip(
            g.HEAD[15:],
            g.assess(answer or trial(), u or vote(), v or vote(), topic),
            strict=True,
        )
    )


def test_full_chain():
    item = outcome()
    assert item["first"] == 2
    assert all(
        item[key] == 1
        for key in (
            "declared",
            "quoted",
            "explained",
            "d3_complete",
            "final_complete",
            "full",
        )
    )
    assert not outcome(topic="P")["full"]


@pytest.mark.parametrize(
    "change",
    [
        {"d1": "W10"},
        {"d2": "C00"},
        {"final": "C11"},
        {"final": "F01"},
        {"final": "F10"},
        {"quote": "H00"},
        {"reason": "P"},
        {"reason": "N"},
    ],
)
def test_disputed_or_partial_never_full(change):
    assert not outcome(u=vote(**change))["full"]


def test_no_splicing_between_issues_or_drafts():
    item = trial()
    item["issues"] *= 2
    marks = (vote()[0], ["W10", "H00"], ["P", "R"])
    row = outcome(item, marks, marks)
    assert row["quoted"] and row["declared"] and not row["explained"]
    assert outcome(trial(1))["quoted"] == 0
    assert outcome(trial(exact=False))["full"] == 0
    assert outcome(trial(length=361))["full"] == 0
    assert outcome(u=vote(d1="W11"))["first"] == -1
    lost = vote(d2="F10", final="O00")
    assert outcome(u=lost, v=lost)["protected_loss"]
    assert not outcome(v=vote(d3="H00"))["d3_complete"]


@pytest.fixture
def data(monkeypatch, tmp_path):
    results = {
        k: (trial() if k != "03" else None, {"events": k, "status": 0, "usage": {}})
        for k in ("01", "02", "03")
    }
    monkeypatch.setattr(
        g.d, "design", lambda: {k: ("rpc", "A", int(k)) for k in results}
    )
    g.prepare(tmp_path, results)
    for reader in "uv":
        path = tmp_path / reader
        packet = g.h.get(path / "passages.json")
        assert sorted(x["text"] for x in packet) == ["a", "b", "c", "z"]
        tags = dict(zip("abcz", vote()[0], strict=True))
        g.h.put(
            path / "votes.json",
            {
                "passages": [
                    [x["id"], tags[x["text"]], "O00", "basis"] for x in packet
                ],
                "reasons": [["r001", "R", "why"]],
            },
        )
    return results


def test_mask_and_rejoin(tmp_path, data):
    head, *records = g.rows(tmp_path, data)
    assert len(records) == 6 and all(len(row) == len(head) for row in records)
    assert [row[head.index("full")] for row in records] == [1, 0, 1, 0, "", ""]
    assert "secret" not in str(records) and "why" not in str(records)


@pytest.mark.parametrize("fault", ["order", "missing", "duplicate", "code", "basis"])
def test_incomplete_review(tmp_path, data, fault):
    path = tmp_path / "u"
    votes = g.h.get(path / "votes.json")
    rows = votes["passages"]
    if fault == "order":
        (path / "passages.json").write_text("[]")
    elif fault == "missing":
        rows.pop()
    elif fault == "duplicate":
        rows.append(rows[0])
    elif fault == "code":
        rows[0][1] = "X00"
    else:
        rows[0][-1] = ""
    (path / "votes.json").write_text(g.h.encode(votes), encoding="utf8")
    with pytest.raises(ValueError):
        list(g.rows(tmp_path, data))
