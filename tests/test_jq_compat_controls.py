"""Offline controls for the fallback experiment. No test executes a downloaded file."""

import json
from types import SimpleNamespace

import pytest

from scripts import endpoint_controls as runner
from scripts import jq_compat_controls as controls

_COMPILE = b"jq: error: syntax error, unexpected //, expecting '}'\njq: 1 compile error\n"


@pytest.mark.parametrize("case", controls._CASES)
def test_grouping_only_adds_parentheses_and_keeps_distinct_false_and_zero(case):
    queries = controls._expressions(case)
    plain, grouped = queries["plain"], queries["grouped"]
    assert grouped.replace(": (", ": ").replace('"unset")', '"unset"') == plain
    assert len(grouped) == len(plain) + 2
    data, expected = controls._sample(case, "forward")
    assert len(json.loads(data)["items"]) == 10
    assert len(expected) == 9
    assert [row.get("metadata", row)["owner"] for row in expected] == [
        "unset",
        "unset",
        "unset",
        True,
        0,
        "",
        [],
        {},
        "north",
    ]
    assert type(expected[4].get("metadata", expected[4])["owner"]) is int
    assert controls._sample(case, "reverse")[1] == list(reversed(expected))
    assert controls._sample(case, "no_matches")[1] == []


@pytest.mark.parametrize("version", controls._VERSIONS)
def test_each_build_receives_the_same_fixed_pairs_and_no_historical_queries(version):
    pairs = []
    for case in controls._CASES:
        for order in ("forward", "reverse", "no_matches"):
            payload, expected = controls._sample(case, order)
            for arm, text in controls._expressions(case).items():
                pairs.append((payload, text, arm, expected))

    def run(expr, data):
        payload, text, arm, expected = pairs.pop(0)
        assert (data, expr) == (payload, text)
        if arm == "plain" and version != "jq-1.8.1":
            return SimpleNamespace(returncode=3, stdout=b"", stderr=_COMPILE)
        return SimpleNamespace(returncode=0, stdout=json.dumps(expected).encode(), stderr=b"")

    report = controls.experiment(version, run)
    assert not pairs
    assert report["counts"]["grouped_matched"] == 12
    assert report["counts"]["grouped_rows"] == 72
    assert report["counts"]["plain_matched" if version == "jq-1.8.1" else "plain_compile_error"] == 12
    assert "sample.test" not in json.dumps(report)


@pytest.mark.parametrize(
    "code,body,err",
    [
        (3, b"", b"jq: 1 compile error"),
        (3, b"[]", _COMPILE),
        (5, b"", _COMPILE),
        (0, b"[false]", b""),
        (0, b"[0]", b"private"),
        (0, b"[]", b""),
        (0, b"[0,1]", b""),
        (0, b"[0.0]", b""),
    ],
)
def test_wrong_type_partial_results_and_different_warnings_are_not_matches(code, body, err):
    with pytest.raises(ValueError):
        controls._outcome(SimpleNamespace(returncode=code, stdout=body, stderr=err), [0])


@pytest.mark.parametrize("version", ["jq-1.6", "jq-1.7.1", "jq-1.8.1", "jq-next"])
@pytest.mark.parametrize("same_size", [True, False])
def test_unknown_executable_never_runs(tmp_path, monkeypatch, version, same_size):
    monkeypatch.setattr(runner, "sys", SimpleNamespace(platform="linux"))
    path = tmp_path / "jq"
    size = runner._COMPAT.get(version, runner._ASSETS["linux"])[1]
    path.write_bytes(b"x" * (size if same_size else 9))
    monkeypatch.setattr(runner.subprocess, "run", lambda *a, **kw: pytest.fail("not a known executable"))
    with pytest.raises(ValueError), runner._verified_jq(path, expected=version):
        pytest.fail("unexpected invocation")


@pytest.mark.parametrize("preexisting", [True, False])
def test_invalid_or_already_published_output_preserves_files(tmp_path, preexisting, capsys):
    dest = tmp_path / "report.json"
    if preexisting:
        dest.write_bytes(b"original")
    with pytest.raises(SystemExit) as e:
        controls.main(["--jq16", "private", "--jq171", "private", "--jq181", "private", "--out", str(dest)])
    assert e.value.code == 2
    if preexisting:
        assert dest.read_bytes() == b"original"
    else:
        assert not dest.exists()
    assert "private" not in capsys.readouterr().err
