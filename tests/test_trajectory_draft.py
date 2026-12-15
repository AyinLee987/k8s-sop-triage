"""End-to-end private previews with fabricated records only."""

import copy
import json
from pathlib import Path
from types import SimpleNamespace
from uuid import UUID

import pytest
from test_log_coverage import POD, PRIVATE, page, record
from test_reported_series import EXPLAINS, ROW, root
from test_reported_series import record as arithmetic
from test_sample_match import twin

from scripts import trajectory_review
from scripts.trajectory_draft import main, materialize
from scripts.trajectory_review import prepare
from triage import sample_match, wording
from triage.reviewer import digest, packet, propose
from triage.trajectory import review


def load(path):
    return json.loads(path.read_bytes())


def save(path, raw):
    path.write_text(json.dumps(raw), encoding="utf8")
    return path


def prepare_one(tmp_path, raw, **options):
    src = save(tmp_path / "incident.json", raw)
    batch = tmp_path / "batch"
    prepare(src, batch, **options)
    [ticket] = load(batch / "local/index.json")
    return src, batch, batch / "local" / ticket / "wording.json"


def limited(**kwargs):
    return record([page(omitted=77, total=104, exclude_filter="null")], **kwargs)


@pytest.mark.parametrize("colliding_ticket", [False, True])
def test_two_reports_local_preview_and_independent_blind_packets(tmp_path, capsys, monkeypatch, colliding_ticket):
    if colliding_ticket:
        tickets = iter(UUID(f"24100000-0000-4000-8000-{i:012x}") for i in range(3))
        monkeypatch.setattr(trajectory_review, "uuid", SimpleNamespace(uuid4=lambda: next(tickets)))
    src = tmp_path / "learn"
    src.mkdir()
    prefix, suffix = "CPU 0%、Pod 无重启、\t", " ；响应时间 42ms。"
    sample = limited(why=prefix + "日志无错误" + suffix)
    median = arithmetic(root(evidence=[]), root())
    raws = {"FL99-r1.json": sample, "FL99-r2.json": median, "FL99-r3.json": record([page()])}
    for name, raw in raws.items():
        save(src / name, raw)
    prev = {p.name: p.read_bytes() for p in src.iterdir()}
    batch, out = tmp_path / "batch", tmp_path / "out"
    assert prepare(src, batch)["wording_notes"] == 2
    listing = (batch / "local/wording.md").read_text(encoding="utf8")
    # An unrelated random ticket can contain a private number by chance.
    # Only omit the verified target of each expected link, once. Keep all
    # visible text, extra links, and unregistered targets under the check.
    for ticket, entry in load(batch / "local/index.json").items():
        name = entry["source"]
        if name in ("FL99-r1.json", "FL99-r2.json"):
            link = f"## [{name}]({ticket}/review.md)"
            assert listing.count(link) == 1
            listing = listing.replace(link, f"## [{name}]", 1)
    for private in (ROW, EXPLAINS, "241", PRIVATE, POD, "日志无错误", "42ms"):
        assert private not in listing
    assert main([str(src), "--batch", str(batch), "--out", str(out)]) == 0
    text = capsys.readouterr()
    assert not text.err and json.loads(text.out) == {"reports": 2, "fields": 2}
    index = load(out / "index.json")
    assert set(index["files"]) == {"FL99-r1.json", "FL99-r2.json"}
    for ticket, entry in load(batch / "local/index.json").items():
        name = entry["source"]
        raw = raws[name]
        folder = batch / "local" / ticket
        blind = packet(review(raw), ticket)
        assert load(batch / "packets" / f"{ticket}.json") == blind
        assert load(folder / "baseline.json") == propose(blind)
        if name not in index["files"]:
            assert not (folder / "wording.json").exists()
            continue
        spec = load(folder / "wording.json")
        result = load(out / index["files"][name])
        assert result["record_digest"] == digest(raw) == spec["record_digest"]
        assert result == wording.preview(raw, spec)
        [field] = result["fields"]
        [edit] = spec["edits"]
        assert edit["before_digest"] == digest(field["before"])
        assert edit["after_digest"] == digest(field["after"])
        assert field["field"] == edit["field"]
        a, b = edit["start"], edit["end"]
        assert field["before"][a:b] == field["removed"]
        assert field["after"] == field["before"][:a] + field["inserted"] + field["before"][b:]
        if raw is sample:
            assert edit["code"] == "log_limits" and edit["calls"] == [1]
            assert field["field"] == "not_causes.0.why"
            assert field["after"] == prefix + "日志展示不全（未展示的行中是否有报错仍待核实）" + suffix
        else:
            assert edit["code"] == "series_median" and edit["basis"] == "root_causes.1.evidence.1"
            assert field["field"] == "root_causes.1.explains"
            assert field["after"] == "所列 7 笔样本的中位数为 160 毫秒 … 用户侧下单中位 241ms"
            assert set(result) == {"version", "record_digest", "fields"}
    assert {p.name: p.read_bytes() for p in src.iterdir()} == prev


@pytest.mark.parametrize(
    "why",
    [
        "日志无错误，方可解除告警。",
        "CPU 正常，日志无错误，才能重启。",
        "若 CPU 正常，日志无错误。",
        "日志无错误，因此可以排除。",
        "日志无错误，CPU 正常，说明可以恢复。",
        "日志无错误，CPU 正常，此判断已撤回。",
        "日志无错误、无 500。",
        "日志无错误，日志无异常。",
        "要求：日志无错误",
        "日志无错误，但有错误。",
        "无错误日志，未检查其他服务。",
        "'日志无错误'",
        "部分日志无错误。",
        "上次，日志无错误。",
        "上游超时，日志无错误。",
    ],
)
def test_never_change_a_condition_quotation_or_second_claim(why):
    assert wording.preview(limited(why=why), None) is None


@pytest.mark.parametrize(
    "extra",
    [
        page(pod_name="cartservice-another"),
        page(total=2, filter="word"),
        page(limit=-1),
        page(previous=True),
        page(container_name="other"),
    ],
)
def test_unclear_or_additional_complete_pages_disallow_an_edit(extra):
    assert wording.preview(record([page(omitted=9)], [extra]), None) is None


def test_no_preview_for_approximation_failed_or_inconsistent_final_record(tmp_path):
    assert not wording.preview(arithmetic(root(explains=EXPLAINS.replace("149", "~149"))), None)
    for key, value in [("exit", 1), ("record_only", True), ("finish_reason", "length")]:
        assert not wording.preview({**limited(), key: value}, None)
    raw = limited()
    raw["messages"][-1]["content"] = "{}"
    src, batch, path = prepare_one(tmp_path, raw)
    assert not path.exists()
    out = tmp_path / "out"
    assert materialize(src, batch, out) == {"reports": 0, "fields": 0, "files": {}}
    assert list(out.iterdir()) == [out / "index.json"]


@pytest.mark.parametrize(
    "key,value",
    [
        ("code", "series_median"),
        ("field", "root_causes.0.cause"),
        ("replacement", "do something"),
        ("start", False),
        ("end", -1),
        ("before_digest", ""),
        ("after_digest", ""),
        ("basis", "sample"),
        ("calls", [True]),
        ("extra", None),
    ],
)
def test_never_obey_a_serialized_edit_or_even_a_numerically_equivalent_bool(tmp_path, key, value):
    raw = limited()
    src, batch, path = prepare_one(tmp_path, raw)
    altered = load(path)
    altered["edits"][0][key] = value
    save(path, altered)
    with pytest.raises(ValueError):
        materialize(src, batch, tmp_path / "out")
    assert not (tmp_path / "out").exists() and load(src) == raw


@pytest.mark.parametrize(
    "change",
    [
        "source",
        "runs",
        "count",
        "invalid",
        "missing",
        "deleted",
        "old",
        "ticket",
        "extra",
        "entry",
        "malformed",
    ],
)
def test_stale_or_malformed_files_never_create_output_or_expose_source(tmp_path, capsys, change):
    src, batch, path = prepare_one(tmp_path, limited())
    local = batch / "local"
    summary = load(local / "summary.json")
    index = load(local / "index.json")
    [entry] = index.values()
    if change == "source":
        save(src, {**load(src), "other": PRIVATE})
    elif change == "runs":
        summary["runs"] = True
    elif change == "count":
        summary["wording_notes"] = True
    elif change == "invalid":
        summary["wording_notes"] = 2
    elif change in ("missing", "deleted"):
        path.unlink()
        if change == "deleted":
            summary["wording_notes"] = 0
    elif change == "old":
        del summary["wording_notes"]
    elif change == "ticket":
        index = {"../" + PRIVATE: entry}
    elif change == "extra":
        index["a" * 32] = copy.deepcopy(entry)
    elif change == "entry":
        entry["source"] = "../" + PRIVATE
    elif change == "malformed":
        path.write_text(PRIVATE, encoding="utf8")
    save(local / "summary.json", summary)
    save(local / "index.json", index)
    out = tmp_path / "out"
    with pytest.raises(SystemExit) as exc:
        main([str(src), "--batch", str(batch), "--out", str(out)])
    text = capsys.readouterr()
    assert exc.value.code == 2 and not text.out and PRIVATE not in text.err and str(src) not in text.err
    assert not out.exists()


def test_batch_validated_in_full_before_materializing_any_field(tmp_path):
    src, batch, out = (tmp_path / k for k in ("src", "batch", "preview"))
    src.mkdir()
    save(src / "FL99-r1.json", limited())
    save(src / "FL99-r2.json", arithmetic(root()))
    prepare(src, batch)
    index = load(batch / "local/index.json")
    save(src / list(index.values())[-1]["source"], record([page()]))
    with pytest.raises(ValueError):
        materialize(src, batch, out)
    assert not out.exists()


def test_output_is_single_use_and_writes_only_fields_that_need_a_change(tmp_path):
    raw = limited()
    src, batch, path = prepare_one(tmp_path, raw)
    out = tmp_path / "out"
    materialize(src, batch, out)
    with pytest.raises(FileExistsError):
        materialize(src, batch, out)
    assert load(src) == raw and path.exists()


def test_no_linked_source_draft_or_preview_parent(tmp_path, monkeypatch):
    src, batch, path = prepare_one(tmp_path, limited())
    target = tmp_path / "target"
    target.mkdir()
    symlink = tmp_path / "shortcut"
    real_links = True
    try:
        symlink.symlink_to(target, target_is_directory=True)
    except OSError:
        # Windows accounts can lack the link-creation privilege. Exercise the
        # exact same checks via the link predicate in that case.
        real_links = False
        symlink.mkdir()
        original = Path.is_symlink
        monkeypatch.setattr(Path, "is_symlink", lambda p: p in (path, symlink) or original(p))
    with pytest.raises(ValueError):
        materialize(src, batch, symlink / "preview")
    assert not list(target.iterdir())
    other = target / path.name
    if real_links:
        path.rename(other)
        path.symlink_to(other)
    with pytest.raises(ValueError):
        materialize(src, batch, target / "preview")


@pytest.mark.parametrize("logs", [True, False])
def test_requires_the_same_monitor_sample_even_when_both_transcripts_are_identical(tmp_path, logs):
    raw, counter = twin(False, with_logs=logs)
    same, support = twin(True, with_logs=logs)
    assert same == raw
    right, wrong = tmp_path / "right", tmp_path / "wrong"
    sample_match.publish(right, raw, counter)
    sample_match.publish(wrong, same, support)
    src, batch, path = prepare_one(tmp_path, raw, sample_dir=right)
    [edit] = load(path)["edits"]
    assert edit["matrix_digest"] == digest(sample_match.restore(right, raw)["matrix"])
    assert edit["code"] == "checkout_counts" and edit["basis"] == "sample.matrix"
    out = tmp_path / "out"
    for bad in (None, wrong, tmp_path / "missing"):
        with pytest.raises(ValueError):
            materialize(src, batch, out, sample_dir=bad)
        assert not out.exists()
    result = materialize(src, batch, out, sample_dir=right)
    [preview] = load(out / result["files"][src.name])["fields"]
    assert "事后核对" in preview["after"] and "1 笔来自其他接口" in preview["after"]
    with pytest.raises(FileExistsError):
        sample_match.publish(right, same, support)
    with pytest.raises(ValueError):
        materialize(src, batch, tmp_path / "collision", sample_dir=right)
    assert not (tmp_path / "collision").exists()
