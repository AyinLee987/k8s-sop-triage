"""Synthetic final polls and private replay, with the original anonymous packet as a control."""

import json
from pathlib import Path

import pytest
from test_sample_match import SECRET, data, observe, ok, text

from scripts.trajectory_review import prepare
from triage import remediate, sample_match, window_exposure
from triage.reviewer import digest, packet
from triage.trajectory import review


def example(*, late=False):
    # Only the first request is shown on a tool page. The hidden completion
    # can move across the time boundary without changing any old sample count.
    seen = ok("visible-request", timestamp="2026-01-02T08:00:00.040+08:00", ms=10, session="shown-owner")
    hidden = ok(
        "private-request",
        timestamp="2026-01-02T00:00:00.400Z" if late else "2026-01-02T00:00:00.100Z",
        ms=230,
        session="private-owner",
    )
    final = [seen, hidden]
    stats, sample = observe([seen], final)
    raw = data(stats, [seen])
    raw["result"] = raw["messages"][-1]["content"] = '{"root_causes":[]}'
    body = text(final)
    expected = window_exposure.capture(stats, remediate._window(body)[0], body)
    return raw, sample, expected


def load(path):
    return json.loads(path.read_bytes())


def check_private(path):
    content = path.read_text(encoding="utf8")
    assert content.strip()
    for marker in (
        SECRET,
        "shown-owner",
        "private-owner",
        "visible-request",
        "private-request",
        "2026-01-02",
    ):
        assert marker not in content


def check_review(root, name, raw, expected, **options):
    source = root / "trace.json"
    source.write_text(json.dumps(raw), encoding="utf8")
    original = source.read_bytes()
    out = root / name
    summary = prepare(source, out, **options)
    if expected is None:
        assert "window_notes" not in summary
    else:
        assert summary["window_notes"] == 1
    assert source.read_bytes() == original
    local = out / "local"
    (ticket,) = load(local / "index.json")
    folder = local / ticket
    assert load(out / "packets" / f"{ticket}.json") == packet(review(raw), ticket)
    summary, details = local / "window.md", folder / "window.json"
    if expected is None:
        assert not summary.exists() and not details.exists()
    else:
        assert digest(load(details)["profile"]) == digest(expected)
        check_private(summary)
        check_private(details)
    return folder


def test_same_final_poll_from_memory_and_disk_without_changing_sample_or_packet(tmp_path):
    raw, sample, profile = example()
    assert profile["nominal"]["requests"]["inside"] == profile["nominal"]["requests"]["crossing"] == 1
    assert profile["nominal"]["sum_before_min_ms"] == 130
    assert profile["sensitivity"]["sum_before_min_ms"] == 125
    old = sample_match.diagnose(raw, sample)
    assert old["matched"] == old["unconfirmed"] == 1
    root = tmp_path / "samples"
    folder = sample_match.publish(root, raw, sample)
    assert folder == root / digest(raw)
    assert load(folder / "sample.json") == old
    assert (folder / "sample.md").read_text(encoding="utf8") == sample_match.markdown(old)
    assert digest(load(folder / "window.json")["profile"]) == digest(profile)
    check_private(folder / "window.json")
    check_private(folder / "window.md")
    with pytest.raises(FileExistsError):
        sample_match.publish(root, raw, sample)
    assert sample_match.restore(root, raw) == {**old, "saved": True}
    check_review(tmp_path, "disabled", raw, None)
    check_review(tmp_path, "live", raw, profile, sample=sample)
    check_review(tmp_path, "saved", raw, profile, sample_dir=root)


def linked(path, monkeypatch):
    target = path.with_name("target.json")
    path.rename(target)
    try:
        path.symlink_to(target)
    except OSError:
        # Creating file links can require a Windows privilege. Simulate
        # that single directory entry while retaining an otherwise valid file.
        target.rename(path)
        original = Path.is_symlink
        monkeypatch.setattr(Path, "is_symlink", lambda p: p == path or original(p))


@pytest.mark.parametrize("bad", ["missing", "truncated", "boolean", "extra", "swapped", "linked"])
def test_rejected_timing_companion_does_not_invalidate_the_original_join(tmp_path, monkeypatch, bad):
    raw, sample, _ = example()
    root = tmp_path / "samples"
    path = sample_match.publish(root, raw, sample) / "window.json"
    restored = sample_match.restore(root, raw)
    assert restored["matched"] == 1 and restored["saved"] is True
    if bad == "missing":
        path.unlink()
    elif bad == "truncated":
        path.write_bytes(b'{"profile":')
    elif bad == "linked":
        linked(path, monkeypatch)
    elif bad == "swapped":
        other, shifted, _ = example(late=True)
        other["extra"] = "another-investigation"
        donor = sample_match.publish(root, other, shifted)
        assert donor != path.parent
        path.write_bytes((donor / "window.json").read_bytes())
    else:
        obj = load(path)
        if bad == "boolean":
            obj["profile"]["nominal"]["requests"]["crossing"] = True
        else:
            obj["profile"]["owner"] = SECRET
        path.write_text(json.dumps(obj), encoding="utf8")
    assert sample_match.restore(root, raw) == restored
    local = check_review(tmp_path, "review", raw, None, sample_dir=root)
    assert load(local / "sample.json") == restored


def test_identical_join_but_distinct_private_clocks_withdraws_only_timing(tmp_path):
    raw, first, a = example()
    identical, second, b = example(late=True)
    assert identical == raw and a != b
    assert sample_match.diagnose(raw, first) == sample_match.diagnose(raw, second)
    root = tmp_path / "samples"
    folder = sample_match.publish(root, raw, first)
    previous = (folder / "sample.json").read_bytes()
    saved = sample_match.restore(root, raw)
    with pytest.raises(FileExistsError):
        sample_match.publish(root, identical, second)
    assert (folder / "sample.json").read_bytes() == previous
    assert sample_match.restore(root, raw) == saved
    local = check_review(tmp_path, "review", raw, None, sample_dir=root)
    assert load(local / "sample.json") == saved
