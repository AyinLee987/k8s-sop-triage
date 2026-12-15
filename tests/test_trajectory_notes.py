"""Batch output contracts using only synthetic local review records."""

import json

from test_cart_scope import ENTRY, REPORT, event, page
from test_symptom_scope import fixture as symptom_fixture
from test_trajectory_review import SECRET, sidecar_record

from scripts.trajectory_review import prepare
from triage import cart_scope
from triage.reviewer import candidate, markdown, packet, propose
from triage.trajectory import review


def cart_record(ms):
    data = sidecar_record(
        page(ENTRY, "cartservice"), page(event(ms=ms)), mechanism="unknown", cause=REPORT, alternatives=[]
    )
    # Monitoring numbers warrant a local display, but there's no independent symptom to separate.
    data["messages"].insert(0, symptom_fixture()[0]["messages"][0])
    return data


def test_cart_batch_notes_keep_measurements_local_and_leave_packets_unchanged(tmp_path):
    src, out = tmp_path / "inputs", tmp_path / "batch"
    src.mkdir()
    records = {
        "FL91-r2.json": cart_record(259),
        "incident.json": sidecar_record(),
        "FL91-r1.json": cart_record(213),
    }
    for name, raw in records.items():
        (src / name).write_text(json.dumps(raw), encoding="utf8")

    summary = prepare(src, out)
    local = out / "local"
    assert summary == json.loads((local / "summary.json").read_bytes())
    assert summary["runs"] == 3 and summary["cart_notes"] == 2
    assert summary["scope_notes"] == summary["catalog_notes"] == summary["syntax_notes"] == 0
    assert not (local / "scope.md").exists()
    listing = (local / "cart.md").read_text(encoding="utf8")
    assert listing.startswith("# 加购耗时的证据范围\n")
    assert listing.index("FL91-r1.json") < listing.index("FL91-r2.json")
    assert listing.count("\n### 加购耗时") == 2
    assert "incident.json" not in listing and "监控数字" not in listing and SECRET not in listing

    index = json.loads((local / "index.json").read_bytes())
    assert {p.name for p in (out / "packets").iterdir()} == {f"{key}.json" for key in index}
    for key, entry in index.items():
        folder = local / key
        name = entry["source"]
        raw = records[name]
        assert json.loads((src / name).read_bytes()) == raw
        trace = review(raw)
        task = packet(trace, key)
        assert json.loads((out / "packets" / f"{key}.json").read_bytes()) == task
        assert json.loads((folder / "candidate.json").read_bytes()) == candidate(raw, task, propose(task))
        text = (folder / "review.md").read_text(encoding="utf8")
        if name == "incident.json":
            assert not (folder / "cart.json").exists() and not (folder / "scope.json").exists()
            assert text == markdown(trace)
            continue
        view = json.loads((folder / "scope.json").read_bytes())
        assert view["measurement"] and not view["separate"]
        note = json.loads((folder / "cart.json").read_bytes())
        assert note == cart_scope.inspect(raw, trace)
        assert "## 监控数字" in text and text.endswith(cart_scope.markdown(note))
        assert f"## [{name}]({key}/review.md)" in listing


def test_no_cart_index_without_notes(tmp_path):
    src = tmp_path / "trace.json"
    src.write_text(json.dumps(sidecar_record()), encoding="utf8")
    out = tmp_path / "batch"
    assert prepare(src, out)["cart_notes"] == 0
    assert not (out / "local" / "cart.md").exists()


def test_failure_timing_and_population_notes_are_local_only(tmp_path):
    from test_failure_timing import cart, ok, sample_report
    from test_frontend_failures import SECRET as log_secret

    record = sample_report(cart(), [ok(11, ms=510)])
    src, out = tmp_path / "trace.json", tmp_path / "out"
    src.write_text(json.dumps(record), encoding="utf8")
    summary = prepare(src, out)
    assert summary["scope_notes"] == summary["timing_notes"] == summary["population_notes"] == 1
    local = out / "local"
    (ticket,) = json.loads((local / "index.json").read_bytes())
    folder = local / ticket
    draft = json.loads((folder / "timing.json").read_bytes())["draft"]
    coverage = json.loads((folder / "population.json").read_bytes())
    assert coverage["unmatched_min"] >= 4
    review_text = (folder / "review.md").read_text(encoding="utf8")
    assert draft["proposed_explains"] in review_text
    for name in ("timing", "population"):
        listing = (local / (name + ".md")).read_text(encoding="utf8")
        assert f"## [trace.json]({ticket}/review.md)" in listing
        assert log_secret not in listing
    assert json.loads(src.read_bytes()) == record
    original = packet(review(record), ticket)
    assert original == json.loads((out / "packets" / (ticket + ".json")).read_bytes())
    assert candidate(record, original, propose(original)) == json.loads(
        (folder / "candidate.json").read_bytes()
    )
    assert "proposed_explains" not in json.dumps(original) and "unmatched_min" not in json.dumps(original)
