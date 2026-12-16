import json
import re

import pytest
from test_trajectory_review import trace

from scripts import trajectory_timeline as timeline
from scripts.trajectory_cost import DEFAULT, FILES


def test_offline_timeline_preserves_real_coordinates_without_raw_fields(tmp_path):
    out = tmp_path / "steps.html"
    assert timeline.build(DEFAULT, out) == {"runs": 24, "turns": 475, "calls": 898}
    text = out.read_text(encoding="utf8")
    payload = re.search(r'id="data">(.*?)</script>', text).group(1)
    data = json.loads(payload)
    runs = {r["name"]: r for r in data["runs"]}
    assert set(runs) == {name[:-5] for name in FILES}
    retry = runs["FL10-r2"]["events"][27]
    assert (retry["turn"], retry["visible_from"], retry["retry_visible_from"]) == (16, 17, 18)
    assert retry["before_zero_match"] == 1876
    window = next(f for f in runs["FL07-r2"]["findings"] if f["code"] == "wider_window_control")
    assert (window["calls"], window["visible_from"]) == ([59, 61], 26)
    assert all(
        k not in payload for k in ("reasoning_content", "tool_call_id", "pod_name", "timestamp", "ticket")
    )
    assert "default-src 'none'" in text and "innerHTML" not in text
    assert "http://" not in text and "https://" not in text
    assert "fetch(" not in text


def test_never_embed_original_record_or_executable_close_tag(tmp_path):
    src = tmp_path / FILES[0]
    record = trace()
    record["private"] = "</script><script>throw 1</script>"
    src.write_text(json.dumps(record), encoding="utf8")
    target = tmp_path / "a.html"
    assert timeline.build(src, target)["runs"] == 1
    text = target.read_text(encoding="utf8")
    for s in (record["private"], "private-value-should-not-survive", "cartservice-abcd"):
        assert s not in text
    with pytest.raises(FileExistsError):
        timeline.build(src, target)
    assert record["private"] not in timeline.render(record)
    assert json.loads(re.search(r'id="data">(.*?)</script>', timeline.render(record)).group(1)) == record


def test_missing_link_never_invents_a_turn(tmp_path):
    src = tmp_path / FILES[0]
    record = trace()
    record["messages"].pop(1)
    src.write_text(json.dumps(record), encoding="utf8")
    target = tmp_path / "a.html"
    with pytest.raises(ValueError, match="chronology"):
        timeline.build(src, target)
    assert not target.exists()
    with pytest.raises(ValueError):
        timeline.build(tmp_path / "other.json", target)


def _record_view(tmp_path, raw, **opts):
    src = tmp_path / FILES[0]
    src.write_text(json.dumps(raw), encoding="utf-8")
    (run,) = timeline.collect(src, **opts)["runs"]
    return run


def test_replay_is_not_a_copy_of_the_retrospective_archive(tmp_path):
    from test_turn_replay import parallel

    a = _record_view(tmp_path, parallel("cartservice-abcdef-12345"))
    b = _record_view(tmp_path, parallel("cartservice-private"))
    assert a["events"][1]["target"] != b["events"][1]["target"]
    assert a["replay"] == b["replay"]
    assert a["replay"]["events"][1]["target"] == 1
    assert "status" not in json.dumps(a["replay"])


def test_query_visibility_respects_opt_in_and_uses_the_visible_reply(tmp_path):
    from test_query_visibility import ERRORS, PRIVATE, _record

    raw = _record("jq", ERRORS["jq"], header="full")
    standard = _record_view(tmp_path, raw)
    assert "query_facts" not in json.dumps(standard)
    expanded = _record_view(tmp_path, raw, include_queries=True)
    projection = expanded["replay"]
    assert projection["events"][1]["query_facts"] == {"count": 0, "stderr": True}
    assert all(s not in json.dumps(projection) for s in ("status", PRIVATE, "jq_expr", "uid", "params"))
    # Archived data is relevant to a retrospective comparison. It cannot
    # change what the already visible tool message said.
    raw["tool_calls"][1]["result"]["data"] = "different stored data"
    changed = _record_view(tmp_path, raw, include_queries=True)
    assert "2" not in changed["query_facts"]
    assert changed["replay"] == projection
    raw["messages"][-1]["content"] = "different terminal report"
    assert _record_view(tmp_path, raw, include_queries=True)["replay"] == projection


def test_conflicting_reply_and_compaction_do_not_fall_back_to_archived_counts(tmp_path):
    from test_turn_replay import empty

    raw = empty()
    msg = raw["messages"][1]
    msg["content"] = msg["content"].replace('"tool_call_id": "0"', '"tool_call_id": "999"')
    run = _record_view(tmp_path, raw)
    # The same mismatched identifier disqualifies the retrospective count, too.
    assert "before_zero_match" not in run["events"][0]
    (event,) = run["replay"]["events"]
    assert event["response"] == "conflict"
    assert "before_zero_match" not in event and "empty" not in event
    raw["num_compactions"] = 1
    assert _record_view(tmp_path, raw)["replay"] == {"available": False}
