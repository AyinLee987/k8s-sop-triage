import io

import pytest

from scripts import fv_secondary_eval as ratings
from scripts import fv_secondary_trial as trial

TICKET = "用户侧 300 个慢请求"
PHRASE = "切换期间这一次失败"
PAPER = {
    "ticket": TICKET,
    "report": PHRASE,
    "secondary": {"2": {"explains": "本次贡献为零"}},
}
SET = {("FV01", "sol"): PAPER, ("FV01", "astra"): {**PAPER, "secondary": {}}}
ITEM = {
    "move": True,
    "ticket_quote": TICKET,
    "report_quote": PHRASE,
    "reason": "other",
    "missing": "none",
}


def test_order_and_missing():
    assert trial.plan(SET) == trial.plan(SET)
    jobs = trial.plan(SET)["jobs"]
    assert len(jobs) == 6 and [r[-1] for r in jobs] == [1, 1, 1, 2, 2, 2]
    assert trial.extract(PAPER, {"2": ITEM}) == {"2": True}
    assert trial.extract(PAPER, {"2": {**ITEM, "ticket_quote": PHRASE}}) == {"2": None}
    assert trial.extract(PAPER, {}) == {"2": None}
    assert trial.extract(PAPER, {"2": {}}) == {"2": None}
    with pytest.raises(ValueError):
        trial.extract(PAPER, {"3": ITEM})


def test_no_test_cases_read(tmp_path, monkeypatch):
    monkeypatch.setattr(
        trial, "get", lambda _: [{"case": "FT01", "slot": "unavailable"}]
    )
    monkeypatch.setattr(
        trial.pilot, "read_ticket", lambda *_: pytest.fail("wrong bank")
    )
    with pytest.raises(ValueError, match="missing archived answer"):
        trial.inputs(tmp_path)


def test_verify_before_binding(tmp_path, monkeypatch):
    monkeypatch.setattr(trial, "inputs", lambda _: SET)

    def call(_, prompt, shape, *, fixed_read):
        assert fixed_read
        assert "FV01" not in prompt and "sol" not in prompt
        assert list(shape["properties"]) == ["2"]
        return {
            "result": {"2": ITEM},
            "usage": {"input_tokens": 800, "output_tokens": 10},
            "seconds": 5,
        }

    monkeypatch.setattr(trial, "call", call)
    monkeypatch.setattr(trial, "verify_session", call)
    root = tmp_path / "demo"
    _, actions = trial.execute(tmp_path, root, audit=False)
    assert len(actions) == 6
    monkeypatch.setattr(
        trial, "call", lambda *_args, **_kwargs: pytest.fail("audit paid")
    )
    paper = {
        "root_causes": [
            {"object": "a", "role": "primary", "cause": "主因"},
            {"object": "b", "role": "secondary", "cause": PHRASE},
        ]
    }
    monkeypatch.setattr(ratings, "diagnosis_block", lambda _: (paper, "complete"))

    def old(_):
        assert (root / "actions.json").is_file()
        true = {
            "causes": [{"position": "对", "target": "a", "ok": True, "quote": "主因"}]
        }
        return {
            ("FV01", "sol"): {
                **true,
                "success": False,
                "extras": [{"target": "b", "quote": PHRASE}],
            },
            ("FV01", "astra"): {**true, "success": True, "extras": []},
        }

    monkeypatch.setattr(ratings, "old_grades", old)
    result = ratings.assess(tmp_path, root, audit=False)
    assert ratings.assess(tmp_path, root) == result
    assert result["measures"]["arms"]["path"]["correct"] == [2, 2]
    assert result["cost"]["path"]["tokens"] == 1620
    assert result["projections"]["path"][0]["passes"] == [2, 2]
    assert result["projections"]["original"][0]["passes"] == [1, 1]
    out = io.StringIO()
    ratings.publish(result, out)
    assert len(out.getvalue().splitlines()) == 13
    assert TICKET not in out.getvalue() and PHRASE not in out.getvalue()
    with pytest.raises(ValueError):
        ratings.selections(SET, actions[:-1])
    with pytest.raises(ValueError):
        ratings.selections(SET, actions + [actions[-1]])
    (root / "actions.json").write_text("[]")
    with pytest.raises(ValueError):
        ratings.assess(tmp_path, root)
