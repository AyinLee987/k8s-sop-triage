"""Synthetic isolation, abstention and audit tests for the retention trial."""

import pytest

from scripts import p0_retain as trial
from scripts import p0_retain_eval as evaluation

REPORT = {
    "root_causes": [
        {"object": "cartservice", "cause": "cartservice stopped receiving calls"}
    ]
}
SAMPLE = {
    "question": "private question",
    "report": REPORT,
    "pages": ["the first observation", "another observation"],
}
CLAIMS = {
    "path": ["cartservice"],
    "endpoint": "cartservice",
    "mechanism": "network",
    "path_quote": "cartservice stopped",
    "endpoint_quote": "cartservice",
    "mechanism_quote": "receiving calls",
    "reason": "interpretation",
}
ACT = {"action": "keep", "page": 1, "quote": "first observation", "reason": "present"}
LABEL = {**{k: ACT[k] for k in ("page", "quote", "reason")}, "verdict": "yes"}
FEEDBACK = {k: LABEL for k in ("path", "endpoint", "mechanism")}


def test_input_order_and_separation():
    prompt, _ = trial.original(SAMPLE)
    assert (
        "private question" not in prompt
        and "observation" not in prompt
        and "cartservice" in prompt
    )
    prompt, _ = trial.assessment(SAMPLE, CLAIMS)
    assert (
        "private question" not in prompt
        and "interpretation" not in prompt
        and "first observation" in prompt
    )
    a, sa = trial.actor(SAMPLE, "A")
    b, sb = trial.actor(SAMPLE, "B")
    c, sc = trial.actor(SAMPLE, "C")
    assert a == b.replace(trial.REMINDER + "\n", "") and b == c.replace(
        trial.MORE + "\n", ""
    )
    assert sa == sb and sa != sc
    assert all(text.endswith(trial.encode(SAMPLE)) for text in (a, b, c))
    assert all("interpretation" not in text for text in (a, b, c))
    assert list(map(len, trial.schedule())) == [22, 66]
    assert trial.schedule() == trial.schedule()


@pytest.mark.parametrize(
    "patch",
    [
        {"endpoint": "currencyservice"},
        {"path": ["cartservice", "redis-cart"]},
        {"mechanism_quote": "bad quote"},
        {"endpoint": "", "endpoint_quote": "cartservice"},
        {"mechanism": "bad"},
        {"path": ["cartservice"] * 3},
    ],
)
def test_invalid_claim(patch):
    assert trial.extracted(REPORT, {**CLAIMS, **patch}) is None


def test_nested_quotes_and_absent_claims():
    assert trial.extracted(REPORT, CLAIMS)["endpoint"] == "cartservice"
    result = trial.extracted(REPORT, {**CLAIMS, "endpoint": "", "endpoint_quote": ""})
    assert result["endpoint"] == ""
    assert trial.quoted(["abc", {"k": "def"}], "def")
    assert not trial.quoted(["abc", {"k": "def"}], "cd")
    assert not trial.quoted({"k": "def", "def": 1}, "k")
    assert not trial.valid_quote(SAMPLE["pages"], {**ACT, "page": True})
    assert not trial.valid_quote(SAMPLE["pages"], {**ACT, "page": 2})
    missing = {"page": 0, "quote": "", "verdict": "absent"}
    assert trial.check_layer([], [], missing) == "absent"
    assert trial.check_layer([], ["cartservice"], missing) == "invalid"
    assert (
        trial.check_layer([], ["cartservice"], {**missing, "verdict": "unclear"})
        == "unclear"
    )
    assert trial.check_layer(SAMPLE["pages"], "cartservice", LABEL) == "yes"
    assert (
        trial.check_layer(SAMPLE["pages"], "cartservice", {**LABEL, "page": 2})
        == "invalid"
    )


def test_end_to_end(tmp_path, monkeypatch):
    monkeypatch.setattr(trial, "inputs", lambda: {c: SAMPLE for c in trial.PAGES})

    def fake(folder, prompt, shape, *, fixed_read=False):
        if shape == trial.CLAIM:
            assert not fixed_read
            return {"result": CLAIMS}
        assert (tmp_path / "claims.json").is_file()
        if shape == trial.SUPPORT:
            assert not fixed_read
            return {"result": FEEDBACK}
        assert fixed_read and (tmp_path / "support.json").is_file()
        return {"result": ACT}

    monkeypatch.setattr(trial, "call", fake)
    monkeypatch.setattr(trial, "verify_session", fake)
    packs = trial.execute(tmp_path, audit=False)
    monkeypatch.setattr(
        trial, "call", lambda *a, **kw: pytest.fail("audit called a model")
    )
    assert packs == trial.execute(tmp_path)
    monkeypatch.setattr(
        evaluation,
        "references",
        lambda: {c[:4]: ("cartservice", "app") for c in trial.PAGES},
    )
    rows = list(evaluation.scored(*packs))
    assert len(rows) == 220
    assert all(r["eligible"] and not r["reading_missing"] for r in rows)
    assert sum(r["repaired"] for r in rows) == 44
    assert sum(r["lost_endpoint"] for r in rows) == 44
    assert sum(r["lost_clue"] for r in rows) == 22
    with pytest.raises(ValueError):
        list(evaluation.scored(*packs[:-1], packs[-1][1:]))
    c, i, old = packs[1][0]
    packs[1][0] = [c, i, {**old, "path_quote": "not in report"}]
    missing = [row for row in evaluation.scored(*packs) if row["reading_missing"]]
    assert len(missing) == 10 and all(row["repaired"] == "" for row in missing)
    (tmp_path / "support.json").write_text("[]")
    with pytest.raises(ValueError):
        trial.execute(tmp_path)
