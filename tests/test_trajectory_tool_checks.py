"""Optional tool checks must stay private and leave the offline review protocol unchanged."""

import json
from types import SimpleNamespace
from uuid import UUID

import pytest
from test_endpoint_query import ADDRESS, BAD_IP, IP, OK, REQUIRED, query
from test_endpoint_retry import FINAL, PORTS
from test_query_comparison import ITERATE
from test_query_visibility import PRIVATE
from test_reported_series import record, root
from test_tool_followup_endpoint import _DATA, _DUAL
from test_tool_followup_log import example
from test_tool_localization_query import _raw
from test_trajectory_cost import SECRET
from test_trajectory_draft import load, save

from scripts import trajectory_review as review

_TITLE = "## 工具错误与补查清单"


def _delayed():
    raw = _raw([query(IP, err=BAD_IP)], [query(REQUIRED, err=ITERATE)], [query(_DUAL, _DATA)])
    system, user, a, slow, b, fast, c, both, final = raw["messages"]
    pause = {"role": "assistant", "content": PRIVATE, "token_count": 1}
    raw.update(messages=[system, user, a, b, fast, pause, slow, c, both, final], num_llm_calls=5)
    raw["tool_calls"].reverse()
    return raw


def _abstained():
    raw = example()
    raw["result"] = raw["messages"][-1]["content"] = "invalid final report"
    return raw


def test_cli_indexes_only_ready_investigations_with_hits_and_counts_each_once(tmp_path, capsys):
    src, out = tmp_path / "src", tmp_path / "batch"
    src.mkdir()
    records = [example(), _delayed(), _raw([query(ADDRESS, OK)]), _abstained(), {"record_only": True}]
    for i, raw in enumerate(records, 1):
        save(src / f"FL01-r{i}.json", raw)
    before = {p.name: p.read_bytes() for p in src.iterdir()}
    assert review.main([str(src), "--out", str(out), "--tool-checks"]) == 0
    local = out / "local"
    summary = load(local / "summary.json")
    assert json.loads(capsys.readouterr().out) == summary
    assert summary["runs"] == 5 and summary["tool_checks_notes"] == 2
    index = (local / "tool_checks.md").read_text(encoding="utf8")
    assert {p.name: p.read_bytes() for p in src.iterdir()} == before
    for ticket, entry in load(local / "index.json").items():
        name = entry["source"]
        folder = local / ticket
        path = folder / "tool_checks.json"
        text = (folder / "review.md").read_text(encoding="utf8")
        if name not in ("FL01-r1.json", "FL01-r2.json"):
            assert not path.exists() and _TITLE not in text
            assert name not in index and ticket not in index
            continue
        assert text.count(_TITLE) == 1
        assert index.count(f"[{name}]({ticket}/review.md)") == 1
        note = load(path)
        assert note["state"] == "ready"
        if name == "FL01-r1.json":
            assert note["first"] == note["first_visible"] == [1]
            assert note["reply_links"] == [{"call": 2, "turn": 2, "visible_from": 3, "for_calls": [1]}]
            assert len(note["rows"]) == 1 and note["rows"][0]["status"] == "exact"
        else:
            assert note["first"] == [3] and note["first_visible"] == [2]
            assert {row["call"] for row in note["rows"]} == {2, 3}
            assert note["reply_links"] == [{"call": 1, "turn": 4, "visible_from": 5, "for_calls": [2, 3]}]
        rendered = index + json.dumps(note) + text.split(_TITLE)[1]
        for token in (
            SECRET,
            PRIVATE,
            "private-row-marker",
            "tool_call_id",
            "jq_expr",
            ".items",
            "Cannot index",
        ):
            assert token not in rendered


def test_shared_replies_are_listed_once_in_visibility_order_with_ties_by_call(tmp_path):
    raw = _raw(
        [query(IP, err=BAD_IP), query(REQUIRED, err=ITERATE)],
        [query(_DUAL, _DATA), query(ADDRESS, OK)],
        [query(FINAL, PORTS)],
    )
    system, user, a, ports_bad, ip_bad, b, addr, both, c, ports, final = raw["messages"]
    pause = {"role": "assistant", "content": PRIVATE, "token_count": 1}
    raw.update(
        messages=[system, user, a, ports_bad, ip_bad, b, c, ports, pause, addr, both, final], num_llm_calls=5
    )
    src, out = save(tmp_path / "incident.json", raw), tmp_path / "batch"
    assert review.prepare(src, out, tool_checks=True)["tool_checks_notes"] == 1
    (ticket,) = load(out / "local/index.json")
    note = load(out / "local" / ticket / "tool_checks.json")
    assert note["first"] == note["first_visible"] == [1, 2]
    assert note["reply_links"] == [
        {"call": 5, "turn": 3, "visible_from": 4, "for_calls": [2]},
        {"call": 3, "turn": 2, "visible_from": 5, "for_calls": [1, 2]},
        {"call": 4, "turn": 2, "visible_from": 5, "for_calls": [1]},
    ]


def test_opt_in_only_adds_local_notes_without_changing_even_an_editable_report(tmp_path, monkeypatch):
    raw = example()
    raw["result"] = raw["messages"][-1]["content"] = record(root())["result"]
    src = save(tmp_path / "incident.json", raw)
    fixed = UUID("00000000-0000-4000-8000-000000000094")
    monkeypatch.setattr(review, "uuid", SimpleNamespace(uuid4=lambda: fixed))
    old, new = tmp_path / "old", tmp_path / "new"
    baseline = review.prepare(src, old)
    enabled = review.prepare(src, new, tool_checks=True)
    assert "tool_checks_notes" not in baseline
    assert enabled == {**baseline, "tool_checks_notes": 1}
    assert not (old / "local/tool_checks.md").exists()
    assert not (old / "local" / fixed.hex / "tool_checks.json").exists()
    assert (new / "local" / fixed.hex / "tool_checks.json").is_file()
    assert [p.name for p in (new / "packets").iterdir()] == [fixed.hex + ".json"]
    for name in ("baseline.json", "candidate.json", "wording.json"):
        relative = f"local/{fixed.hex}/{name}"
        assert (old / relative).read_bytes() == (new / relative).read_bytes()
    for relative in ("local/index.json", f"packets/{fixed.hex}.json"):
        assert (old / relative).read_bytes() == (new / relative).read_bytes()


@pytest.mark.parametrize("raw", [_raw([query(ADDRESS, OK)]), _abstained(), {"record_only": True}])
def test_zero_is_reported_without_a_phantom_private_index(tmp_path, raw):
    src = save(tmp_path / "incident.json", raw)
    out = tmp_path / "batch"
    result = review.prepare(src, out, tool_checks=True)
    assert result["tool_checks_notes"] == load(out / "local/summary.json")["tool_checks_notes"] == 0
    assert not (out / "local/tool_checks.md").exists()
    assert not list((out / "local").glob("*/tool_checks.json"))


def test_reconciliation_cannot_silently_accept_a_preparation_only_flag(tmp_path):
    src = save(tmp_path / "incident.json", example())
    batch, replies, out = tmp_path / "batch", tmp_path / "replies", tmp_path / "results"
    review.prepare(src, batch)
    (ticket,) = load(batch / "local/index.json")
    replies.mkdir()
    save(replies / f"{ticket}.json", load(batch / "local" / ticket / "baseline.json"))
    args = [str(src), "--batch", str(batch), "--replies", str(replies), "--out", str(out)]
    with pytest.raises(SystemExit) as exc:
        review.main([*args, "--tool-checks"])
    assert exc.value.code == 2 and not out.exists()
    assert review.main(args) == 0 and (out / f"{ticket}.json").is_file()
