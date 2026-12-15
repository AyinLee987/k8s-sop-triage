import json
import re

import pytest

from scripts import trajectory_timeline as timeline
from scripts.trajectory_cost import DEFAULT, FILES
from test_trajectory_review import trace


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
