"""Synthetic identity and schedule controls. No installed SDK or worker pool required."""

from copy import deepcopy
from types import SimpleNamespace

import pytest
from test_dispatch_response import _Model

from scripts import dispatch_pool_controls as study


def _message(n, m):
    return {
        "role": "assistant",
        "tool_calls": [
            {
                "id": f"private-{i}",
                "type": "function",
                "function": {"name": "synthetic", "arguments": "{}"},
            }
            for i in range(n, m)
        ],
    }


def _worker(row):
    return _Model(**{**row, "function": _Model(**row["function"])})


@pytest.mark.parametrize("fault", ["cloned", "id", "type", "name", "raw", "duplicate", "reordered"])
def test_worker_must_be_from_the_same_index_and_keep_argument_bytes(fault):
    message = _message(0, 4)
    calls = [_worker(row) for row in message["tool_calls"]]
    response = SimpleNamespace(tool_calls=calls)
    target = calls[2]
    study._check_worker(target, message, response)
    if fault == "cloned":
        target = deepcopy(target)
    elif fault == "id":
        target.id += "changed"
    elif fault == "type":
        target.type = "other"
    elif fault == "name":
        target.function.name = "other"
    elif fault == "raw":
        target.function.arguments = "{ }"
    elif fault == "duplicate":
        message["tool_calls"].append(deepcopy(message["tool_calls"][2]))
    elif fault == "reordered":
        response.tool_calls.reverse()
    with pytest.raises(ValueError):
        study._check_worker(target, message, response)


def _session(reverse):
    pool = study._Pool(None, reverse=reverse, adopt=True, projections_only=False)
    for message in (_message(0, 2), _message(2, 6)):
        pool.messages.append(message)
        batch = message["tool_calls"]
        for req in reversed(batch) if reverse else batch:
            label = req["id"]
            pool.checked.append(label)
            pool.archive.append({"tool_call_id": label, "result": {"status": "success"}})
            pool.messages.append({"role": "tool", "tool_call_id": label, "content": label})
    return pool


def test_only_the_controlled_reordering_is_removed_from_paired_results():
    forward, reverse = _session(False), _session(True)
    assert forward.messages != reverse.messages and forward.archive != reverse.archive
    study.mixed._identical(forward.capture(), reverse.capture())
    reverse.messages[-1]["content"] += " "
    with pytest.raises(ValueError):
        study.mixed._identical(forward.capture(), reverse.capture())


@pytest.mark.parametrize("reverse", [True, False])
@pytest.mark.parametrize("fault", ["label", "reply", "client", "extra", "lost", "worker", "other_order"])
def test_disallow_duplicate_missing_or_swapped_receipts_even_when_counts_match(reverse, fault):
    pool = _session(reverse)
    if fault == "label":
        pool.messages[0]["tool_calls"][0]["id"] = pool.messages[0]["tool_calls"][1]["id"]
    elif fault == "reply":
        pool.messages[-1] = deepcopy(pool.messages[-2])
    elif fault == "client":
        pool.archive[-1] = deepcopy(pool.archive[-2])
    elif fault == "extra":
        pool.archive.append(deepcopy(pool.archive[-1]))
    elif fault == "lost":
        pool.messages.pop()
    elif fault == "worker":
        pool.checked.reverse()
    else:
        pool.reverse = not pool.reverse
    with pytest.raises(ValueError):
        pool.capture()


def test_wrong_or_occupied_paths_never_load_a_dispatcher(tmp_path, capsys, monkeypatch):
    dest = tmp_path / "private.json"
    monkeypatch.setattr(study.coach_dispatch, "_dispatcher", lambda *_: pytest.fail("must reject"))
    args = ["--source", "private-source", "--jq", "private-jq", "--printer", "private-data", "--out", str(dest)]
    for occupied in (False, True):
        if occupied:
            dest.write_bytes(b"keep")
        with pytest.raises(SystemExit) as error:
            study.main(args)
        captured = capsys.readouterr()
        assert error.value.code == 2 and "private-" not in captured.err and not captured.out
        assert dest.read_bytes() == b"keep" if occupied else not dest.exists()
