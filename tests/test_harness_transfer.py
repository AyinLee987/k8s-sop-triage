"""No live model, grading inputs, repository data or actual tool processes required."""

import json

import pytest

from scripts.harness_probe import audit, check_patch, first_difference
from scripts.harness_session import decode, encode, put, safe
from scripts.harness_transfer import freeze, locked


def run(*calls, move=0):
    return {
        "reads": [{"issued": n, "ok": True, "text": "receipt"} for n in calls],
        "result": {"move": move, "cited": list(calls), "reason": "brief"},
    }


def test_divergence_distinguishes_paths_and_actions():
    a = run(5, 4)
    assert first_difference(a, run(5, 4)) is None
    assert first_difference(a, run(5, 4, move=2)) == {"decision": [0, 2]}
    assert first_difference(a, run(5)) == {"read": 2, "before": 4, "after": None}
    assert first_difference(a, run(6, 4, move=2)) == {
        "read": 1,
        "before": 5,
        "after": 6,
    }


@pytest.mark.parametrize(
    "patch",
    ["", " ", "参照 paymentservice", "查 500", "检查购物车", "默认移出", "a" * 181],
)
def test_no_sample_instructions(patch):
    with pytest.raises(ValueError):
        check_patch(patch)


@pytest.mark.parametrize(
    "move,cited", [(True, [1]), (0, []), (3, [1]), (2, [False]), (0, [9])]
)
def test_actor_output_is_not_trusted(move, cited):
    with pytest.raises(ValueError):
        audit({"reason": "x", "move": move, "cited": cited}, run(1)["reads"], 2)


def test_only_stable_edits_can_transfer():
    first = {"base": run(1, 2), "general": run(1, 3)}
    patches = {
        "base": "",
        "general": "compare",
        "domain": "correlate",
        "composed": "both",
    }
    report = {
        "general": {"verdict": "helped", "evidence": "observed"},
        "source": "general",
        "cue": "when relevant",
    }
    selected = freeze(report, patches, first, first)
    assert selected["mode"] == "experience" and selected["patch"] == "compare"
    second = {**first, "general": run(1, 4)}
    assert freeze(report, patches, first, second)["rejected"] == ["unstable"]
    no_change = {**first, "general": first["base"]}
    assert freeze(report, patches, no_change, no_change)["mode"] == "one_off"
    assert freeze({"source": "NO_ENTRY"}, patches, first, first)["mode"] == "one_off"
    combined = {**first, "composed": run(3, 4)}
    report.update(source="composed", composed=report["general"])
    assert freeze(report, patches, combined, combined)["rejected"] == ["combined_edits"]


def test_freeze_blocks_changed_order(tmp_path):
    path = tmp_path / "lock.json"
    assert locked(path, [1, 2]) == locked(path, [1, 2])
    with pytest.raises(ValueError):
        locked(path, [2, 1])


def test_audit_catches_unexpected_requests(tmp_path):
    row = run(3)
    put(tmp_path / "1.json", row["reads"][0])

    def event(kind, **values):
        return encode({"type": "item.completed", "item": {"type": kind, **values}})

    wire = [
        event("tool_call", tool="exec"),
        event(
            "mcp_tool_call", server="archive", tool="receipt", arguments={"issued": 3}
        ),
        event("agent_message", text=json.dumps(row["result"])),
        encode(
            {
                "type": "turn.completed",
                "usage": {"input_tokens": 30, "output_tokens": 4},
            }
        ),
    ]
    decoded = decode("\n".join(wire), tmp_path, True)
    assert decoded["reads"] == row["reads"]
    for extra in (event("command_execution"), event("web_search"), wire[1], wire[-1]):
        with pytest.raises(ValueError):
            decode("\n".join([extra, *wire]), tmp_path, True)
    with pytest.raises(ValueError):
        decode("\n".join(wire), tmp_path, False)
    with pytest.raises(ValueError):
        decode("\n".join(wire[2:]), tmp_path, True)


def test_labels_rejected():
    with pytest.raises(ValueError):
        safe("FL09-r1")
    with pytest.raises(ValueError):
        safe("grades_final.json")
