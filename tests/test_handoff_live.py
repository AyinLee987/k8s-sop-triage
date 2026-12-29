"""R250. The check must validate both the sealed input and post-draft cutoff."""

import hashlib
import json
from pathlib import Path

import pytest

from scripts import handoff_live as live


def synthetic(path: Path):
    (path / "opened").write_text("100")
    (path / "end").write_text("120")
    (path / "transport").mkdir()
    live.h.put(path / "transport" / "01.json", {"encoded": 102 * 10**9})
    entries = []
    draft = {
        "object": "a",
        "role": "primary",
        "cause": "CPU 排队",
        "explains": "请求延迟",
    }
    change = {"index": 1, "action": "revise", "quote": "排队", "basis": "P99 对照"}
    for name, items, at, answer in (
        ("draft", [draft], 103, live.gate.REVIEW["B"]),
        ("revisions", [change], 115, live.gate.FINISH),
    ):
        form = {"items": items}
        live.h.put(path / (name + ".json"), {**form, "time": at})
        digest = hashlib.sha256(
            json.dumps(form, sort_keys=True, ensure_ascii=False).encode()
        ).hexdigest()
        entries.append(
            {
                "at": at * 10**9,
                "sent": at * 10**9 + 100,
                "args": digest,
                "result": live.r.live.checksum(answer),
                "ok": True,
                "name": name,
            }
        )
    (path / "handoffs.jsonl").write_text(
        "".join(json.dumps(x) + "\n" for x in entries), encoding="utf8"
    )


def test_complete(tmp_path):
    synthetic(tmp_path)
    info = live.handoff(tmp_path, "B")
    assert info["roles"] == ["primary"] and info["changes"] == [
        [1, "cause", 4, 2, "revise"]
    ]
    assert info["draft_ms"] == 3000 and info["review_ms"] == 15000


@pytest.mark.parametrize(
    "issue", ["late_query", "changed_text", "swapped", "direct", "timestamp", "extra"]
)
def test_reject_changed_review(tmp_path, issue):
    synthetic(tmp_path)
    arm = "B"
    if issue == "late_query":
        live.h.put(tmp_path / "transport" / "02.json", {"encoded": 110 * 10**9})
    if issue == "changed_text":
        (tmp_path / "draft.json").write_text('{"time":103,"items":[]}', encoding="utf8")
    if issue == "swapped":
        arm = "C"
    if issue == "direct":
        arm = "A"
    if issue == "timestamp":
        (tmp_path / "end").write_text("110")
    if issue == "extra":
        f = tmp_path / "handoffs.jsonl"
        f.write_text(f.read_text() * 2)
    with pytest.raises(ValueError):
        live.handoff(tmp_path, arm)


def test_case_order_and_prior_case_pair_still_available():
    old = live.grade.identities()
    new = live.grade.identities(**live.CHECKS)
    assert {c for c, _ in old.values()} == {"FL06", "FV08"}
    assert {c for c, _ in new.values()} == {"FV08", "FV01"}
    states = dict.fromkeys(new, "complete")
    states["003"] = "timeout"
    jobs = live.grade.jobs(states, **live.CHECKS)
    assert len(jobs) == 10 and all(s != "003" for s, _ in jobs.values())
    with pytest.raises(ValueError):
        live.grade.identities(("FV08", "FV08"))
