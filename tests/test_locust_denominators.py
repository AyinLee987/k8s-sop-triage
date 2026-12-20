"""Do not use rounded percentages to pick one Locust snapshot."""

import json
from copy import deepcopy

import pytest
from test_locust_pages import MAIN, POD, query, record, row, table

from scripts.trajectory_review import publish_incident
from triage import incident_receipt, locust_review, trajectory


def snapshot(n, failures):
    rows = table()
    rows[3] = row("GET", "/cart", n - 130, failures)
    rows[4] = row("POST", "/cart")
    rows[-1] = row("", "Aggregated", n, failures)
    return [MAIN + line for line in rows]


def render(*snapshots):
    raw = record(*([query(rows)] for rows in snapshots))
    note = locust_review.inspect(raw, trajectory.review(raw))
    old = deepcopy(note)
    message = locust_review.markdown(note)
    assert note == old and note["request_linked"] is False
    assert POD not in message and "14 个请求系列" in message
    assert "不可相加" in message
    return message


def test_equal_rates_different_denominators_keep_complete_rows_only():
    rows = (
        snapshot(2342, 9)[-1:] + snapshot(2343, 9) + [MAIN] + snapshot(2345, 9) + [MAIN] + snapshot(2349, 9)
    )
    message = render(rows)
    assert "9/2342" not in message
    assert "分母有 2343、2345、2349" in message
    for line, total in ((19, 2343), (38, 2345), (57, 2349)):
        assert f"第 {line} 行 · 9/{total}（0.38%）" in message


@pytest.mark.parametrize(
    ("first", "other"),
    [
        ((2343, 9), (2343, 9)),  # Same snapshot repeated.
        ((2343, 9), (4698, 18)),  # Same rounded rate, different failure count.
        ((2343, 9), (2543, 9)),  # Same failures, different rate.
        ((2343, 0), (2349, 0)),  # No failures, separate denominators are routine.
    ],
)
def test_no_ambiguity_notice_for_these_pairs(first, other):
    message = render(snapshot(*first), snapshot(*other))
    assert message.count("第 18 行 ·") == 2 and "分母有" not in message


def test_positive_failure_can_display_zero_and_float_boundaries_match_locust():
    message = render(snapshot(30000, 1), snapshot(31000, 1), snapshot(160, 23))
    assert "1/30000（0.00%）" in message and "分母有 30000、31000" in message
    assert "23/160（14.37%）" in message and "14.38%" not in message


def test_publication_receipt_integrity_and_private_details(tmp_path):
    raw = record([query(snapshot(2343, 9) + snapshot(2349, 9))])
    raw["finished_at"] = "now"
    src = tmp_path / "incident.json"
    src.write_text(json.dumps(raw), encoding="utf8")
    assert publish_incident(tmp_path) == "published"
    receipt = incident_receipt.markdown(tmp_path, raw, "published")
    assert "[复核首页]" in receipt
    private = tmp_path / "review/local"
    (ticket,) = json.loads((private / "index.json").read_bytes())
    for path in (private / "locust.md", private / ticket / "review.md"):
        body = path.read_text(encoding="utf8")
        assert "9/2349（0.38%）" in body and "分母有 2343、2349" in body
    packet = tmp_path / "review/packets" / f"{ticket}.json"
    for path in (packet, private / "overview.md"):
        assert "9/2349" not in path.read_text(encoding="utf8") + receipt
    assert json.loads(src.read_bytes()) == raw
