"""Use the pinned synthetic printer fixture and an in-memory Holmes reply. No external tools."""

import json
from collections import Counter
from copy import deepcopy
from pathlib import Path

import pytest

_PRINTER = Path(__file__).resolve().parents[1] / "experiments/tableprinter/printer.json"
_PRIVATE = "private-synthetic-value"


@pytest.fixture
def controls():
    from scripts import table_column_controls

    return table_column_controls


@pytest.fixture
def printer(tmp_path):
    path = tmp_path / "printer.json"
    path.write_bytes(_PRINTER.read_bytes())
    return path


def test_load_preserves_all_original_streams_and_column_definitions(controls, printer):
    original = printer.read_bytes()
    items = controls._load(printer)
    assert items == json.loads(original) and printer.read_bytes() == original
    assert len(items) == 12
    assert Counter(item["variant"] for item in items) == {"original": 4, "dropped": 4, "repaired": 4}


@pytest.mark.parametrize(
    "change",
    ["case", "kind", "columns", "variant", "stdout", "stderr", "extra", "missing", "reorder", "duplicate"],
)
def test_no_forged_or_incomplete_printer_stream_is_accepted(controls, printer, change):
    items = json.loads(printer.read_bytes())
    if change == "missing":
        items.pop()
    elif change == "reorder":
        items.reverse()
    elif change == "duplicate":
        # Ordinary JSON loading would silently keep the original, last value.
        original = printer.read_bytes()
        altered = original.replace(b"{", b'{"case":"untrusted",', 1)
        assert json.loads(altered) == items
        printer.write_bytes(altered)
    else:
        items[0][change] = _PRIVATE
    if change != "duplicate":
        printer.write_text(json.dumps(items, indent=2) + "\n", encoding="utf8")
    with pytest.raises(ValueError):
        controls._load(printer)


def test_a_missing_printer_file_is_rejected(controls, tmp_path):
    with pytest.raises((ValueError, OSError)):
        controls._load(tmp_path / "absent.json")


def test_a_symlink_to_correct_bytes_is_not_a_regular_fixture(controls, printer, monkeypatch):
    link = printer.with_name("alias.json")
    try:
        link.symlink_to(printer)
    except OSError:
        # Also exercise the check on Windows accounts without symlink creation rights.
        link.write_bytes(printer.read_bytes())
        original = Path.is_symlink
        monkeypatch.setattr(Path, "is_symlink", lambda self: self == link or original(self))
    with pytest.raises((ValueError, OSError)):
        controls._load(link)


def _reply(item):
    error = item["stderr"].rstrip("\n") or None
    lines = item["stdout"].splitlines()
    header, rows = (None, []) if error else (lines[0], lines[1:])
    return {
        "scope": {"namespace": "boutique", "field_selector": None, "label_selector": None},
        "notes": [],
        "stderr": error,
        "header": header,
        "rows": rows,
        "count": len(rows),
    }


def test_matrix_checks_every_row_including_empty_cells_and_dropped_columns(controls, printer, monkeypatch):
    items = controls._load(printer)
    before = deepcopy(items)
    calls = []

    def reply(folder, template, item):
        calls.append((item["case"], item["variant"]))
        return _reply(item)

    monkeypatch.setattr(controls, "_reply", reply)
    result = controls._matrix(printer.parent, "synthetic", items)
    assert items == before
    assert Counter(calls) == Counter((item["case"], item["variant"]) for item in before)
    summary = result["summary"]
    assert (summary["cases"], summary["calls"]) == (4, 12)
    assert (summary["repaired_complete"], summary["dropped_complete"]) == (2, 0)


@pytest.mark.parametrize(
    "variant,damage",
    [
        ("original", "stderr"),
        ("original", "header"),
        ("original", "boolean"),
        ("dropped", "rows"),
        ("dropped", "count"),
        ("dropped", "namespace"),
        ("repaired", "header"),
        ("repaired", "missing_value"),
        ("repaired", "side_column"),
        ("repaired", "field_selector"),
        ("repaired", "label_selector"),
        ("repaired", "notes"),
        ("repaired", "stderr"),
        ("repaired", "extra"),
    ],
)
def test_malformed_envelopes_or_changed_neighboring_cells_invalidate_the_run(
    controls, printer, monkeypatch, variant, damage
):
    changed = []

    def reply(folder, template, item):
        result = _reply(item)
        target = "slice_missing" if damage == "missing_value" else "service_complete"
        if item["case"] != target or item["variant"] != variant:
            return result
        changed.append(damage)
        if damage == "rows":
            result["rows"].reverse()
        elif damage == "missing_value":
            row = result["rows"][0]
            assert "<none>" in row
            result["rows"][0] = row.replace("<none>", "frontend")
        elif damage == "side_column":
            row = result["rows"][0]
            assert "frontend" in row
            result["rows"][0] = row.replace("frontend", "internal")
        elif damage in ("namespace", "field_selector", "label_selector"):
            result["scope"][damage] = _PRIVATE
        elif damage == "notes":
            result["notes"] = [_PRIVATE]
        elif damage == "boolean":
            assert result["count"] == 0
            result["count"] = False
        elif damage == "count":
            result["count"] += 1
        else:
            result[damage] = _PRIVATE
        return result

    monkeypatch.setattr(controls, "_reply", reply)
    with pytest.raises(ValueError):
        controls._matrix(printer.parent, "synthetic", controls._load(printer))
    assert changed == [damage]


def _args(root, out):
    return [
        "--source",
        str(root / "source"),
        "--jq",
        str(root / "jq"),
        "--printer",
        str(root / "printer.json"),
        "--out",
        str(out),
    ]


def test_cli_only_publishes_to_a_new_file(controls, tmp_path, monkeypatch):
    out = tmp_path / "summary.json"
    args = _args(tmp_path, out)
    result = {"synthetic": True, "summary": {"cases": 4, "calls": 12}}
    calls = []

    def reproduce(source, jq, printer):
        calls.append((source, jq, printer))
        return result

    monkeypatch.setattr(controls, "reproduce", reproduce)
    assert controls.main(args) == 0 and json.loads(out.read_bytes()) == result
    out.write_bytes(b"earlier result")
    with pytest.raises(SystemExit) as exc:
        controls.main(args)
    assert exc.value.code == 2 and out.read_bytes() == b"earlier result"
    assert calls == [(tmp_path / "source", tmp_path / "jq", tmp_path / "printer.json")]


def test_cli_never_exports_an_unverified_report_or_error_payload(controls, tmp_path, monkeypatch, capsys):
    out = tmp_path / "invalid.json"

    def fail(source, jq, printer):
        raise ValueError(f"{_PRIVATE} {source} {jq} {printer}")

    monkeypatch.setattr(controls, "reproduce", fail)
    with pytest.raises(SystemExit) as exc:
        controls.main(_args(tmp_path, out))
    assert exc.value.code == 2 and not out.exists()
    captured = capsys.readouterr()
    assert not captured.out and _PRIVATE not in captured.err and str(tmp_path) not in captured.err


def test_a_wrong_generated_selector_field_fails_even_with_all_twelve_valid_replies(
    controls, printer, monkeypatch
):
    generate = controls.table_columns.proposals
    changed = []

    def wrong_field(raw):
        plans = generate(raw)
        if len(raw["tool_calls"]) == 1:
            (plan,) = plans
            if plan.params and plan.params["kind"] == "services":
                original = plan.params["columns"]
                assert "APP:.spec.selector.app" in original
                plan.params["columns"] = original.replace(
                    "APP:.spec.selector.app", "APP:.spec.selector.component"
                )
                changed.append(True)
        return plans

    monkeypatch.setattr(controls, "_reply", lambda folder, template, item: _reply(item))
    monkeypatch.setattr(controls.table_columns, "proposals", wrong_field)
    with pytest.raises(ValueError):
        controls._matrix(printer.parent, "synthetic", controls._load(printer))
    assert changed
