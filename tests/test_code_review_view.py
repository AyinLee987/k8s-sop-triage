"""Static R406 review board. Only invented pages and replies."""

import json

from scripts import code_review_view as view
from scripts.code_review_score import score


def sample():
    labels, pages, replies = {}, {}, {}
    # Target, first choice, trace leader. Include a false positive and a miss.
    for i, (target, pick, leader) in enumerate(
        ("aba", "aac", "abc", "aba", "aab", "cab", "aaa", "bbb"), 1
    ):
        k = f"c{i:03}"
        labels[k] = {"service": target, "fault": "synthetic"}
        pages[k] = {
            "eligible": i != 8,
            "metrics": [
                ["a_cpu", 10],
                ["a-db_mem", 10],
                ["b_latency", 9 if i != 2 else 10],
                ["private", 1],
            ],
            "trace": [
                [leader, "op_1", [12, 7, 9, 0, 0], [4, 11, 22, 0, 0], 2],
                ["a", "private", None, None, 0],
            ],
            "emitter": leader if leader in "ab" else None,
        }
        if i < 8:
            replies[k] = {
                "service": pick,
                "dispatch": "send" if i == 4 else "hold",
                "sha": "private",
            }
    pages["c003"]["trace"][0][3] = None
    pages["c008"].update(trace=[], metrics=[], duplicate="c007")
    replies["c007"] = None
    result = score(["a", "b"], pages, replies, labels)
    return (
        {"score": result, "labels": labels, "usage": "private"},
        replies,
        {"pages": pages},
    )


def test_review_lists_keep_the_scored_order_and_exclusions():
    report, replies, data = sample()
    board = view.project(report, replies, data)
    assert board["send_wrong"] == ["c004"]
    assert board["errors"] == ["c001", "c003"]
    primary = board["rules"]["primary"]
    assert primary["caught"] == ["c001"]
    assert primary["missed"] == ["c003"]
    assert primary["false_positive"] == ["c005", "c006"]
    assert board["rules"]["gap"]["selected"] == ["c002", "c001", "c003"]
    assert board["quota"] == 3 and not board["passed"]
    rows = board["rows"]
    assert rows["c001"]["metrics"] == [["a_cpu", 10], ["b_latency", 9]]
    assert rows["c001"]["gap"] == 0.1
    assert rows["c001"]["trace"] == ["a", "op_1", [12, 9], [4, 22]]
    assert rows["c003"]["trace"][-1] is None and rows["c003"]["emitter"] is None
    assert rows["c006"]["outside"]
    assert rows["c007"]["eligible"] and rows["c007"]["service"] is None
    assert not rows["c008"]["eligible"] and rows["c008"]["duplicate"] == "c007"
    assert rows["c008"]["trace"] is None and rows["c008"]["metrics"] == []


def test_render_uses_sealed_inputs_and_escapes_embedded_json(monkeypatch):
    report, replies, data = sample()
    data["pages"]["c001"]["trace"][0][1] = "</script><script>bad()</script>"
    monkeypatch.setattr(view.result, "verified", lambda: report)
    monkeypatch.setattr(view.result.run, "verified", lambda: (replies, "private"))
    monkeypatch.setattr(view.result.source, "verified", lambda: data)
    html = view.render()
    assert "__DATA__" not in html and "private" not in html
    assert "default-src 'none'" in html and "https:" not in html
    assert html.count("</script>") == 2
    payload = html.split('<script id="data" type="application/json">')[1].split(
        "</script>"
    )[0]
    assert json.loads(payload) == view.project(report, replies, data)
