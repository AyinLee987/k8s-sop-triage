"""Hand-written cart controls and simulated go test output. No checkout or toolchain needed."""

import json
from copy import deepcopy
from hashlib import sha256
from itertools import combinations
from pathlib import Path
from types import SimpleNamespace

import pytest

from experiments.business import cart_boundary as boundary

FIELDS = ("case", "http", "catalog", "cart", "addresses", "dialed", "admitted", "handled", "units")
CONTROLS = (
    ("catalog_error", 500, "Unavailable", "none", 1, False, False, False, 0),
    ("empty_resolver", 500, "OK", "Unavailable", 0, False, False, False, 0),
    ("dial_failed", 500, "OK", "Unavailable", 1, True, False, False, 0),
    ("intercepted", 500, "OK", "Unavailable", 1, True, True, False, 0),
    ("before_write", 500, "OK", "Unavailable", 1, True, True, True, 0),
    ("after_write", 500, "OK", "Unavailable", 1, True, True, True, 2),
    ("success", 302, "OK", "OK", 1, True, True, True, 2),
)
PRIVATE = "PRIVATE_SYNTHETIC_BUILD_LOG"


@pytest.fixture
def rows():
    return [dict(zip(FIELDS, values, strict=True)) for values in CONTROLS]


@pytest.fixture(autouse=True)
def offline(monkeypatch):
    def unexpected(*args, **kwargs):
        pytest.fail("unexpected external call")

    monkeypatch.setattr(boundary.catalog_path.subprocess, "run", unexpected)
    monkeypatch.setattr(boundary.upstream, "urlopen", unexpected)


def test_verified_orders_without_mutating_or_aliasing_input(rows):
    shuffled = [dict(reversed(row.items())) for row in rows[::-1]]
    saved = deepcopy(shuffled)
    result = boundary.verified(shuffled)
    assert result == rows and all(tuple(r) == FIELDS for r in result)
    result[0]["cart"] = PRIVATE
    assert shuffled == saved


@pytest.mark.parametrize("field", FIELDS)
def test_each_field_required_with_its_exact_json_type(rows, field):
    # Floats and booleans can compare equal to integer observations in Python.
    wrong = dict(zip(FIELDS, (1, 500.0, [], None, True, 0, 0, 0, False), strict=True))
    invalid = deepcopy(rows)
    del invalid[0][field]
    with pytest.raises(ValueError):
        boundary.verified(invalid)
    rows[0][field] = wrong[field]
    with pytest.raises(ValueError):
        boundary.verified(rows)


@pytest.mark.parametrize("left,right", list(combinations(range(7), 2)))
def test_no_interchangeable_control_labels_even_for_failed_rpcs(rows, left, right):
    a, b = rows[left], rows[right]
    a["case"], b["case"] = b["case"], a["case"]
    with pytest.raises(ValueError):
        boundary.verified(rows)


@pytest.mark.parametrize(
    "index,field,value",
    [
        (0, "case", "other"),
        (6, "http", 200),
        (0, "catalog", "OK"),
        (0, "cart", "Unavailable"),
        (1, "addresses", 1),
        (1, "dialed", True),
        (2, "admitted", True),
        (3, "handled", True),
        (4, "units", 2),
        (5, "units", 0),
        (6, "session", PRIVATE),
    ],
)
def test_each_observation_must_agree_with_the_control(rows, index, field, value):
    rows[index][field] = value
    with pytest.raises(ValueError):
        boundary.verified(rows)


def test_complete_list_with_each_control_exactly_once(rows):
    for broken in (None, tuple(rows), rows[:-1], rows + rows[:1], rows[:-1] + rows[:1], [None, *rows[1:]]):
        with pytest.raises(ValueError):
            boundary.verified(broken)


def test_remaining_failure_pairs_at_each_observation_boundary(rows):
    failed = [row["case"] for row in rows[:-1]]
    result = boundary.indistinguishable(rows)
    assert [step["added"] for step in result] == [
        "http",
        "caller",
        "resolver",
        "dial",
        "server",
        "handler",
        "write",
    ]
    assert [step["groups"] for step in result] == [1, 2, 3, 3, 4, 5, 6]
    assert [step["tied_pairs"] for step in result] == [15, 10, 6, 6, 3, 1, 0]
    assert [step["unresolved"] for step in result] == [
        [failed],
        [failed[1:]],
        [failed[2:]],
        [failed[2:]],
        [failed[3:]],
        [["before_write", "after_write"]],
        [],
    ]
    assert boundary.indistinguishable(rows[:-1]) == result


@pytest.fixture
def source(tmp_path, monkeypatch):
    # A miniature lock and one synthetic file exercise the real overlay selection.
    filename = "src/frontend/deployment_details.go"
    stub = b"func init() { go loadDeploymentDetails() }\n"
    path = tmp_path / filename
    path.parent.mkdir(parents=True)
    path.write_bytes(stub)
    monkeypatch.setattr(boundary.upstream, "LOCK", {filename: sha256(stub).hexdigest()})
    monkeypatch.setattr(boundary.catalog_path, "os", SimpleNamespace(environ={}))
    return tmp_path


def process(rows, *, name="TestCartBoundary", passed=True, copies=1, code=0):
    line = "CART_BOUNDARY=" + json.dumps(rows) + "\n"
    events = [
        {"Test": "TestProductRoute", "Action": "output", "Output": "CART_BOUNDARY=[]\n"},
        {"Test": "TestProductRoute", "Action": "pass"},
        {"Test": name, "Action": "output", "Output": PRIVATE + "\n"},
    ]
    for _ in range(copies):
        for part in (line[:6], line[6:30], line[30:]):
            events.append({"Test": name, "Action": "output", "Output": part})
    if passed:
        events.append({"Test": name, "Action": "pass"})
    return SimpleNamespace(returncode=code, stdout="\n".join(map(json.dumps, events)).encode())


def test_capture_binds_exact_overlay_test_and_split_result(source, monkeypatch, rows):
    launched = []

    def fake_run(cmd, *, cwd, env, **kwargs):
        launched.append(cwd)
        assert cmd[:3] == ["go", "test", "-json"]
        assert "-run=^TestCartBoundary$" in cmd and "-count=1" in cmd
        assert env["GOPROXY"] == env["GOSUMDB"] == "off"
        assert cwd != source / "src/frontend"
        assert "loadDeploymentDetails()" not in (cwd / "deployment_details.go").read_text()
        (path,) = [Path(arg.split("=", 1)[1]) for arg in cmd if arg.startswith("-overlay=")]
        overlay = Path(boundary.__file__).resolve().with_name("overlay") / "cart_boundary_test.go"
        assert overlay.is_file()
        assert json.loads(path.read_bytes()) == {"Replace": {str(cwd / overlay.name): str(overlay)}}
        return process(rows)

    monkeypatch.setattr(boundary.catalog_path.subprocess, "run", fake_run)
    with pytest.raises(TypeError):
        boundary.capture(str(source))
    assert boundary.capture(source / "src") == rows
    assert len(launched) == 1 and not launched[0].exists()
    assert "go loadDeploymentDetails()" in (source / "src/frontend/deployment_details.go").read_text()


@pytest.mark.parametrize(
    "change",
    [{"code": 1}, {"name": "TestCartBoundaryExtra"}, {"passed": False}, {"copies": 0}, {"copies": 2}],
)
def test_unconfirmed_or_duplicate_result_fails_privately(source, rows, monkeypatch, capsys, change):
    fake = process(rows, **change)
    monkeypatch.setattr(boundary.catalog_path.subprocess, "run", lambda *a, **kw: fake)
    out = source / "summary.json"
    with pytest.raises(SystemExit) as exc:
        boundary.main(["--source", str(source), "--out", str(out)])
    captured = capsys.readouterr()
    assert exc.value.code == 2 and not out.exists()
    assert not captured.out and captured.err and PRIVATE not in captured.err
    assert str(source) not in captured.err


@pytest.mark.parametrize("repeats", [1, 3, 20])
def test_repeat_reads_are_independent_and_order_invariant(rows, tmp_path, monkeypatch, repeats):
    calls = []

    def capture(path):
        calls.append(path)
        offset = len(calls) % 7
        return deepcopy(rows[offset:] + rows[:offset])

    monkeypatch.setattr(boundary, "capture", capture)
    result = boundary.run(tmp_path, repeats)
    assert calls == [tmp_path] * repeats
    assert result["version"] == 1 and result["revision"] == boundary.upstream.REVISION
    assert result["repeats"] == repeats and result["cases"] == rows
    assert result["cumulative"] == boundary.indistinguishable(rows)
    assert json.loads(json.dumps(result, allow_nan=False)) == result


@pytest.mark.parametrize("repeats", [0, -1, 21, True, 1.0, "2", None])
def test_invalid_repeats_rejected_before_capture(monkeypatch, tmp_path, repeats):
    monkeypatch.setattr(boundary, "capture", lambda _: pytest.fail("unexpected capture"))
    with pytest.raises(ValueError):
        boundary.run(tmp_path, repeats)


def test_second_trial_cannot_silently_lose_the_cart_write(rows, monkeypatch, tmp_path):
    changed = deepcopy(rows)
    changed[5]["units"] = 0
    trials = iter([rows, changed])
    monkeypatch.setattr(boundary, "capture", lambda _: next(trials))
    with pytest.raises(ValueError):
        boundary.run(tmp_path, 2)


def test_cli_publishes_only_to_new_file(rows, source, monkeypatch, capsys):
    calls = []

    def fake_run(*args, **kwargs):
        calls.append(True)
        return process(rows[::-1])

    monkeypatch.setattr(boundary.catalog_path.subprocess, "run", fake_run)
    out = source / "summary.json"
    args = ["--source", str(source), "--out", str(out), "--repeats", "2"]
    assert boundary.main(args) == 0
    captured = capsys.readouterr()
    assert json.loads(captured.out) == {"runs": 2, "controls": 7} and not captured.err
    data = out.read_text(encoding="utf8")
    report = json.loads(data)
    assert report["cases"] == rows and report["repeats"] == 2
    assert PRIVATE not in data and str(source) not in data
    with pytest.raises(SystemExit) as exc:
        boundary.main(args)
    assert exc.value.code == 2 and len(calls) == 2
    assert out.read_text(encoding="utf8") == data


def test_concurrent_creation_cannot_be_overwritten(rows, monkeypatch, tmp_path):
    out = tmp_path / "summary.json"

    def capture(source):
        out.write_bytes(b"preserve")
        return rows

    monkeypatch.setattr(boundary, "capture", capture)
    with pytest.raises(SystemExit) as exc:
        boundary.main(["--source", str(tmp_path), "--out", str(out)])
    assert exc.value.code == 2 and out.read_bytes() == b"preserve"
