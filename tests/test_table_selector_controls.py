"""Offline boundaries for the pinned Kubernetes table template. No tool programs are executed."""

import json
from pathlib import Path

import pytest

_RELATIVE = Path("holmes/plugins/toolsets/kubernetes.yaml")
_PRIVATE = "synthetic-private-marker"


@pytest.fixture
def controls():
    from scripts import table_selector_controls

    return table_selector_controls


def _source(tmp_path):
    source = tmp_path / "source"
    path = source / _RELATIVE
    path.parent.mkdir(parents=True)
    # Match the pinned size and delimiter positions so a failed digest cannot be masked by shape checks.
    lines = [f"# {_PRIVATE}"] * 301 + ["script: |"] + ["  # synthetic"] * 101 + ["transformers:"]
    path.write_bytes(("\n".join(lines) + "\n").encode().ljust(34112))
    return source, path


@pytest.mark.parametrize("damage", ["missing", "directory", "mismatch"])
def test_only_the_pinned_regular_yaml_file_can_supply_a_template(tmp_path, controls, damage):
    source, path = _source(tmp_path)
    if damage != "mismatch":
        path.unlink()
        if damage == "directory":
            path.mkdir()
    with pytest.raises((ValueError, OSError)):
        controls._template(source)


@pytest.mark.parametrize("depth", range(5))
def test_a_link_in_the_source_path_is_rejected_before_reading_the_target(
    tmp_path, controls, monkeypatch, depth
):
    source, path = _source(tmp_path)
    linked = source.joinpath(*_RELATIVE.parts[:depth])
    # Exercise directory links even on Windows without native symlink creation privileges.
    is_link, original_open, original_resolve = Path.is_symlink, Path.open, Path.resolve

    def resolve(self, *args, **kwargs):
        if self == linked or linked in self.parents:
            return tmp_path / "other-target" / self.relative_to(linked)
        return original_resolve(self, *args, **kwargs)

    def checked_open(self, *args, **kwargs):
        if self == path:
            pytest.fail("must reject the linked path before reading its contents")
        return original_open(self, *args, **kwargs)

    monkeypatch.setattr(Path, "is_symlink", lambda self: self == linked or is_link(self))
    monkeypatch.setattr(Path, "open", checked_open)
    monkeypatch.setattr(Path, "resolve", resolve)
    with pytest.raises((ValueError, OSError)):
        controls._template(source)


@pytest.mark.parametrize("field", ["field", "label", "pattern"])
@pytest.mark.parametrize(
    "bad",
    [
        "NULL",
        "Null",
        " null",
        "null ",
        "null\n",
        " ",
        "none",
        "app=example",
        "{{ value }}",
        False,
        True,
        0,
        1.0,
        b"null",
        [],
        {},
        ["null"],
    ],
)
def test_render_rejects_values_outside_the_closed_synthetic_matrix(controls, field, bad):
    params = {"field": None, "label": "", "pattern": "null"}
    params[field] = bad
    with pytest.raises(ValueError):
        controls._render("synthetic fixed text", **params)


def _args(root, out):
    return ["--source", str(root / "private-source"), "--jq", str(root / "private-jq"), "--out", str(out)]


@pytest.mark.parametrize("failure", [ValueError, OSError])
def test_verification_failure_never_publishes_or_echoes_inputs(
    tmp_path, controls, monkeypatch, capsys, failure
):
    out = tmp_path / "new.json"

    def fail(source, jq):
        raise failure(f"{source} {jq} {_PRIVATE}")

    monkeypatch.setattr(controls, "reproduce", fail)
    with pytest.raises(SystemExit) as exc:
        controls.main(_args(tmp_path, out))
    assert exc.value.code == 2 and not out.exists()
    captured = capsys.readouterr()
    assert not captured.out
    for text in (_PRIVATE, "private-source", "private-jq", str(tmp_path), "Traceback"):
        assert text not in captured.err


def test_cli_requires_a_fresh_artifact_and_refuses_overwrite_before_verification(
    tmp_path, controls, monkeypatch
):
    report = {"synthetic": True, "model_calls": 0, "summary": {"cases": 1}}
    out = tmp_path / "summary.json"
    calls = []

    def fake(source, jq):
        calls.append((source, jq))
        return report

    monkeypatch.setattr(controls, "reproduce", fake)
    args = _args(tmp_path, out)
    assert controls.main(args) == 0
    assert json.loads(out.read_bytes()) == report
    original = b"independent result\n"
    out.write_bytes(original)
    with pytest.raises(SystemExit) as exc:
        controls.main(args)
    assert exc.value.code == 2 and out.read_bytes() == original
    assert calls == [(tmp_path / "private-source", tmp_path / "private-jq")]


def test_cli_never_replaces_a_file_created_while_verification_is_running(tmp_path, controls, monkeypatch):
    out = tmp_path / "racing.json"

    def other_writer(source, jq):
        out.write_bytes(b"another writer")
        return {"synthetic": True, "summary": {}}

    monkeypatch.setattr(controls, "reproduce", other_writer)
    with pytest.raises(SystemExit) as exc:
        controls.main(_args(tmp_path, out))
    assert exc.value.code == 2 and out.read_bytes() == b"another writer"


def _answer(folder, template, field, label, pattern, sample="normal"):
    rows = {
        "normal": ["null  blue", "east  null", "west  blue", "south null"],
        "empty": [],
        "unrelated": ["west  blue", "south NULL"],
        "substring": ["west  nullable"],
    }[sample]
    if field:
        rows = []
    if label:
        rows = rows[:2]
    if pattern:
        rows = [r for r in rows if pattern in r]
    return {
        "count": len(rows),
        "header": None if field else "NAME  TIER",
        "rows": rows,
        "scope": {"namespace": "synthetic", "label_selector": label or None, "field_selector": field or None},
        "stderr": "error from server (BadRequest): invalid selector" if field else None,
        "notes": [],
    }


def test_matrix_replays_all_variants_and_empty_page_controls(controls, monkeypatch):
    monkeypatch.setattr(controls, "_reply", _answer)
    assert controls._matrix(None, "") == {
        "cases": 27,
        "selector_errors": 9,
        "before_text": 60,
        "after_text": 56,
    }
    assert controls._empty_controls(None, "") == {"empty": [0, 0], "unrelated": [0, 2], "substring": [1, 1]}


@pytest.mark.parametrize(
    "key,value", [("count", False), ("scope", {}), ("header", ""), ("stderr", None), ("notes", ["extra"])]
)
def test_error_envelope_must_match_as_well_as_the_number_of_rows(controls, monkeypatch, key, value):
    def changed(*args):
        result = _answer(*args)
        if result["stderr"]:
            result[key] = value
        return result

    monkeypatch.setattr(controls, "_reply", changed)
    with pytest.raises(ValueError):
        controls._matrix(None, "")


def test_unchanged_count_cannot_hide_a_difference_between_both_empty_pages(controls, monkeypatch):
    def changed(*args, sample):
        result = _answer(*args, sample=sample)
        if sample == "empty":
            result["notes"] = ["different"]
        return result

    monkeypatch.setattr(controls, "_reply", changed)
    with pytest.raises(ValueError):
        controls._empty_controls(None, "")
