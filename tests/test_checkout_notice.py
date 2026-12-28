import json

import pytest

from scripts import checkout_notice as notice


@pytest.fixture
def archive():
    base = notice.BASE
    rcv = base / f"receiver-{notice.CLUSTER}"
    data = notice.read(base / "FL10@sop-lab-3.json")
    journal = [
        json.loads(line)
        for line in (rcv / "events.jsonl").read_text(encoding="utf8").splitlines()
    ]
    start = next(e for e in data["receiver_events"] if e["event"] == "start")
    rec = notice.read(rcv / start["incident"] / "incident.json")
    return data, journal, rec


def test_replay():
    rows = notice.collect()
    for limit in (300, 476, None):
        counts = notice.summarize(rows, limit)
        assert [counts[k] for k in ("n", "missing", "A", "B", "C")] == [18, 0, 1, 9, 10]
        assert counts["extra_notice"] == ["FL10"] and not counts["extra_prompt"]
        assert counts["shorter"] == (["FV06"] if limit == 476 else [])
        assert not counts["boundary"]
    deliveries = [r for r in rows if r["delivery"] is not None]
    assert len(deliveries) == 9 and all(
        r["kind"] == "skip" and r["stamp_matches"] for r in deliveries
    )
    assert all(r["ready"] < r["am"] < r["delivery"] for r in deliveries)
    assert [r["case"] for r in rows if r["initial"]] == ["FV03"]


def test_exact_cutoffs_and_no_backdating():
    rows = notice.collect()
    assert notice.summarize(rows, 11)["B"] == 1
    assert notice.summarize(rows, 281.999)["extra_notice"] == []
    assert notice.summarize(rows, 282)["extra_notice"] == ["FL10"]
    assert "FL10" in notice.summarize(rows, 282)["boundary"]
    item = next(row for row in rows if row["case"] == "FL10")
    item["median"] = 200
    assert notice.summarize(rows)["B"] == 9
    item["median"] = 201
    assert notice.summarize(rows)["B"] == 10


def test_missing_files_keep_fixed_denominator(tmp_path):
    result = notice.summarize(notice.collect(tmp_path))
    assert result["missing"] == result["n"] == 18


@pytest.mark.parametrize(
    "part", ["prompt", "key", "namespace", "time", "journal", "attempts", "order", "id"]
)
def test_damaged_or_ambiguous(archive, part):
    data, journal, rec = archive
    if part == "prompt":
        rec["prompt"] = rec["prompt"].replace("197", "198")
    if part == "key":
        rec["alerts"][0]["fingerprint"] = "abc"
    if part == "namespace":
        rec["alerts"][0]["labels"]["namespace"] = "other"
    if part == "time":
        rec["started_at"] = data["times"]["hold_end"]
    if part == "journal":
        data["receiver_events"].pop()
    if part == "attempts":
        rec["observed"]["checkout_attempts"] = 0
    if part == "order":
        data["receiver_events"].reverse()
    if part == "id":
        rec["incident"] = "other"
    with pytest.raises(ValueError):
        notice.inspect("FL10", data, journal, lambda _: rec)


def test_notice_is_visible_even_if_no_new_key_matches(archive):
    data, journal, rec = archive
    for events in (data["receiver_events"], journal):
        for event in events:
            if (
                event.get("event") == "skip"
                and event.get("incident") == rec["incident"]
            ):
                event["keys"] = []
    row = notice.inspect("FL10", data, journal, lambda _: rec)
    assert row["delivery"] == 282 and row["stamp_matches"] is False
