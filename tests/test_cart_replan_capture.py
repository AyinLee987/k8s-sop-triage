"""The branching experiment may compress identical observations, never distinct histories."""

import json
from collections import Counter
from itertools import permutations

import pytest

from scripts import cart_replan_capture as capture


def test_every_path_including_both_service_orders_uses_its_actual_receipts():
    paths = []
    receipts = {}

    def dispatch(action, history):
        prefix = tuple(h["tool_call_id"] for h in history)
        assert all(h is receipts[prefix[: i + 1]] for i, h in enumerate(history))
        path = (*prefix, action)
        assert path not in receipts
        paths.append(path)
        receipts[path] = {"tool_call_id": action}
        return {"reply": action}, receipts[path]

    tape = capture._tree(dispatch)
    expected = {("entry", *pair) for pair in permutations(capture._ACTIONS, 2)}
    assert {path for path in paths if len(path) == 3} == expected
    assert Counter(p[-1] for p in paths) == {"entry": 1, **dict.fromkeys(capture._ACTIONS, 5)}
    assert len(tape) == 6


@pytest.mark.parametrize("fault", ["branch", "history", "binding"])
def test_no_compression_on_inconsistent_branch(fault):
    def dispatch(action, history):
        page = {"reply": action}
        receipt = {"tool_call_id": action}
        if len(history) == 2:
            if fault == "branch":
                page["reply"] += history[-1]["tool_call_id"]
            elif fault == "history":
                history[0]["data"] = "changed"
            else:
                receipt["tool_call_id"] = "wrong"
        return page, receipt

    with pytest.raises(ValueError, match="inconsistent cart"):
        capture._tree(dispatch)


@pytest.mark.parametrize(
    ("case", "rpc", "term", "conflict"),
    [
        ("quote", "quote", "synthetic reason", False),
        ("convert", "convert", "synthetic reason", False),
        ("word_in_description", "quote", "ping failed", False),
        ("health_in_description", "convert", "unhealthy", False),
        ("probes", None, None, False),
        ("conflict", "quote", "synthetic reason", True),
    ],
)
def test_hidden_records_are_determined_by_the_fixed_sources(case, rpc, term, conflict):
    rows = capture._wire(case).splitlines()
    assert len(rows) == 12322
    for i in range(9):
        error, done = (json.loads(s[s.index("{") :]) for s in rows[-18 + i * 2 :][:2])
        assert done["http.resp.status"] == 500 and done["http.req.path"] == "/cart"
        assert done["http.req.id"] == f"synthetic-{i}"
        if not rpc:
            assert error["message"] == "probe" and "http.req.id" not in error
            continue
        assert (error["session"] != done["session"]) is conflict
        assert error["http.req.id"] == done["http.req.id"]
        assert error["error"] == capture.pages._ERRORS[rpc] + "rpc error: code = Unavailable desc = " + term


def test_cli_does_not_replace_an_existing_capture(tmp_path):
    target = tmp_path / "capture.json"
    target.write_text("keep", encoding="utf8")
    with pytest.raises(SystemExit):
        capture.main(["--out", str(target), "--source", "unused", "--jq", "unused"])
    assert target.read_text(encoding="utf8") == "keep"
