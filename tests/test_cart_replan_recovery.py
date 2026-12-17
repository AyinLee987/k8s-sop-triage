"""Small synthetic tapes only. No Holmes source, actual capture, model or live read."""

import hashlib
import json
from copy import deepcopy
from types import SimpleNamespace
from unittest.mock import Mock, mock_open

import pytest
from test_cart_exclusion_retry import sample
from test_cart_feedback import Call
from test_cart_hint_recovery import _open
from test_cart_replan_score import _capture
from test_cart_retry_evidence import _error, _retry
from test_cart_rpc_rejection import CONVERT, PRIVATE
from test_log_funnel import POD

from scripts import cart_replan_recovery as replay
from triage import cart_experiment, cart_feedback, holmes_io


def _tape(kind="quote"):
    params, text = sample()
    old = text.splitlines()[0]
    entry = _capture("entry", cart_feedback.TOOL, params, text)
    receipt = {
        "tool_call_id": "entry",
        "tool_name": cart_feedback.TOOL,
        "result": {"status": "success", "params": params, "data": text},
    }
    hint, entry["tagged"] = cart_feedback.trial(entry["request"], Call(receipt), retry=True)
    assert hint == "ping"
    rows = {
        "quote": [_error(), old],
        "residual": [_error(error=CONVERT + " unhealthy"), old],
        "conflict": [_error(session="other-browser"), old],
        "unresolved": [old],
    }[kind]
    narrow_rows = [old] if kind == "residual" else rows
    return {
        "pages": {
            "entry": entry,
            "open": _capture("open", cart_feedback.TOOL, *_open(*rows)),
            "narrow": _capture("narrow", cart_feedback.TOOL, *_retry(narrow_rows)),
        }
    }


@pytest.mark.parametrize("action", ["open", "narrow"])
@pytest.mark.parametrize("kind", ["quote", "residual", "conflict", "unresolved"])
def test_original_messages_round_trip_and_only_selected_replies_enter_the_archive(action, kind):
    pages = _tape(kind)["pages"]
    before = deepcopy(pages)
    data, targets = replay._archive(pages["entry"], pages[action], action)
    assert targets == 1 and pages == before
    assert data["messages"][1] == pages["entry"]["tagged"]
    clean = holmes_io.evidence_history(data)
    assert cart_experiment.check(data, cart_feedback.MODE)[0] is None
    for offset, key in enumerate(("entry", action)):
        assert clean[2 * offset]["tool_calls"] == [pages[key]["request"]]
        assert clean[2 * offset + 1] == pages[key]["reply"]
        assert pages[key]["reply"]["content"].endswith(data["tool_calls"][offset]["result"]["data"])
    assert len(clean) == 5 and len(data["tool_calls"]) == 2


class _Only:
    def __init__(self, values):
        self.values = values

    def __getitem__(self, key):
        assert key in self.values, "accessed a label or an unselected page"
        return self.values[key]


@pytest.mark.parametrize("action", ["open", "narrow"])
def test_only_selected_pages_are_accessible_and_uncompared_is_not_unresolved(action):
    tapes = []
    for kind in ("quote", "residual", "conflict", "unresolved"):
        pages = _tape(kind)["pages"]
        tapes.append(_Only({"pages": _Only({k: pages[k] for k in ("entry", action)})}))
    arm = replay._arm(tapes, action)
    assert arm["worlds"] == arm["requests"] == 4
    assert arm["distinct_replies"] == (4 if action == "open" else 3)
    found = 2 if action == "open" else 1
    assert arm["visible_pairs"] == found
    assert arm["legacy"] == {
        "match": {"no_exact_request": 4} if action == "open" else {"next_turn": 4},
        "worlds_with_recovery": 0 if action == "open" else 1,
        "resolved": 0 if action == "open" else 1,
        "unresolved": 0 if action == "open" else 2,
        "conflicts": 0 if action == "open" else 1,
        "uncompared": 4 if action == "open" else 0,
    }
    assert arm["recovery"] == {
        "worlds_with_recovery": found,
        "worlds_with_conflict": 1,
        "worlds_all_unresolved": 3 - found,
        "state": {"recovered": found, "conflict": 1, "unresolved": 3 - found, "unverified": 0},
    }


@pytest.mark.parametrize("damage", ["id", "tool", "echo", "header", "entry", "params", "different_action"])
def test_modified_receipts_or_nonmatching_parameters_do_not_become_negative_results(damage):
    pages = _tape()["pages"]
    target = pages["open"]
    if damage == "id":
        target["request"]["id"] = "entry"
    elif damage == "tool":
        target["request"]["function"]["name"] = "different"
    elif damage == "echo":
        target["reply"]["content"] = target["reply"]["content"].replace(POD, "frontend-other", 1)
    elif damage == "header":
        pages["entry"]["tagged"] = pages["entry"]["reply"]
    elif damage == "entry":
        pages["entry"]["reply"]["content"] += "different"
    elif damage == "params":
        fn = target["request"]["function"]
        fn["arguments"] = fn["arguments"].replace('"limit": 3', '"limit": 4')
        target["reply"]["content"] = target["reply"]["content"].replace('"limit": 3', '"limit": 4')
    else:
        pages["open"] = pages["narrow"]
    with pytest.raises(ValueError):
        replay._arm([{"pages": pages}], "open")


@pytest.mark.parametrize("damage", ["missing", "off_by_one", "wrong_rpc", "wrong_action"])
def test_mismatching_recovered_citations_are_rejected(monkeypatch, damage):
    original = replay.cart_hint_recovery.audit

    def changed(data):
        rows = original(data)
        if damage == "missing":
            return []
        evidence = rows[0]["evidence"]
        if damage == "off_by_one":
            evidence["error_line"] += 1
        elif damage == "wrong_rpc":
            evidence["rpc"] = "currencyservice.Convert"
        else:
            evidence["method"] = "narrow"
        return rows

    monkeypatch.setattr(replay.cart_hint_recovery, "audit", changed)
    with pytest.raises(ValueError):
        replay._arm([_tape()], "open")


def _paths(monkeypatch, *, existing=False, valid=True):
    # Exercise the real digest verifier without reading any local file.
    raw = json.dumps({"tapes": [_tape()]}).encode()
    if valid:
        monkeypatch.setattr(replay.driver, "CAPTURE", hashlib.sha256(raw).hexdigest())
    capture = Mock()
    capture.is_symlink.return_value = False
    capture.is_file.return_value = True
    capture.stat.return_value = SimpleNamespace(st_size=len(raw))
    capture.read_bytes.return_value = raw
    out = Mock()
    out.exists.return_value = existing
    out.is_symlink.return_value = False
    out.open = mock_open()
    monkeypatch.setattr(replay, "Path", {"input": capture, "output": out}.__getitem__)
    return capture, out


def test_cli_only_reports_closed_counts_and_reconstruction_boundary(monkeypatch, capsys):
    capture, out = _paths(monkeypatch)
    replay.main(["--capture", "input", "--out", "output"])
    capture.read_bytes.assert_called_once_with()
    out.open.assert_called_once_with("x", encoding="utf8", newline="\n")
    text = out.open().write.call_args.args[0]
    report = json.loads(text)
    assert report["arms"] == json.loads(capsys.readouterr().out)
    assert set(report["arms"]) == {"open", "narrow"}
    assert report["capture"] == replay.driver.CAPTURE
    assert report["synthetic"] is True and report["model_calls"] == report["live_queries"] == 0
    assert report["reconstructed"] == ["client_receipts", "followup_hint_if_applicable", "turns"]
    for secret in (POD, PRIVATE, "synthetic-", "request complete", "error_line", "Unavailable"):
        assert secret not in text


@pytest.mark.parametrize("existing", [False, True])
def test_cli_refuses_existing_output_or_a_different_capture(monkeypatch, capsys, existing):
    capture, out = _paths(monkeypatch, existing=existing, valid=existing)
    with pytest.raises(SystemExit) as error:
        replay.main(["--capture", "input", "--out", "output"])
    assert error.value.code == 2
    assert capture.read_bytes.call_count == (0 if existing else 1)
    out.open.assert_not_called()
    assert capsys.readouterr().err == "Could not verify synthetic cart recovery.\n"
