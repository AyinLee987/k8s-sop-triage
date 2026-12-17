"""Synthetic paging, compile diagnostics and target binding, without running a shell or jq."""

from copy import deepcopy

import pytest

from scripts import deployment_fallback_controls as lab
from triage import jq_fallback


def _record(pages, failed):
    error = jq_fallback._DIAGNOSTIC + "\n" + lab._PLAIN + "\njq: 1 compile error" if failed else None
    rows = [] if failed else lab._expected(pages)
    return {
        "scope": {"resource": "deployments", "api_version": "apps/v1", **lab.deployments._SCOPE},
        "notes": [],
        "matches_found": len(rows),
        "total_items_processed": 0 if failed else sum(map(len, pages)),
        "results": rows,
        "stderr": error,
    }


def test_layouts_cover_filtered_and_empty_inputs_and_output_types():
    cases = list(lab._layouts())
    assert (len(cases), sum(map(len, cases)), sum(len(p) for case in cases for p in case)) == (11, 17, 37)
    assert sum(len(lab._expected(c)) for c in cases) == 27
    assert all(not lab._expected(c) for c in cases[-2:]) and cases[-2] != cases[-1]
    tags = [[row["tag"] for row in lab._expected(case)] for case in cases[:3]]
    assert tags == [["missing tag"] * 3, [True, 0, ""], [[], {}, "canary"]]
    assert type(tags[1][0]) is bool and type(tags[1][1]) is int
    assert [r["key"] for r in lab._expected(cases[6])] == ["c", "b", "a"]
    assert jq_fallback.grouped(lab._PLAIN) == lab._GROUPED
    assert lab._fixed(True) == {**lab._fixed(False), "jq_expr": lab._GROUPED}


@pytest.mark.parametrize("failed", (True, False))
@pytest.mark.parametrize(
    "damage", ("reads", "resource", "namespace", "note", "processed", "matches", "error", "contents", "ok")
)
def test_do_not_treat_a_zero_count_as_no_reads(failed, damage):
    pages = lab._fixture("split", lab._VALUES[1])
    data = _record(pages, failed)
    reads = 1 if failed else 2
    if damage == "reads":
        reads = 3 - reads
    if damage == "resource":
        data["scope"]["resource"] = "pods"
    if damage == "namespace":
        data["scope"]["namespace"] = "foreign"
    if damage == "note":
        data["notes"] = ["partial"]
    if damage == "processed":
        data["total_items_processed"] = False
    if damage == "matches":
        data["matches_found"] += 1
    if damage == "error":
        data["stderr"] = lab._GROUPED
    if damage == "contents":
        if failed:
            data["results"] = [{}]
        else:
            data["results"][1]["tag"] = False
    before = deepcopy(data)
    if damage == "ok":
        lab._check(data, pages, reads, failed)
    else:
        with pytest.raises(ValueError):
            lab._check(data, pages, reads, failed)
    assert before == data


def test_existing_success_wrapper_still_requires_all_pages(monkeypatch):
    stub = lab.deployments.paged
    monkeypatch.setattr(
        stub,
        "_capture",
        lambda *a: ('{"stderr":null,"notes":[],"results":[],"matches_found":0,"total_items_processed":0}', 1),
    )
    with pytest.raises(ValueError):
        stub.reply(None, None, None, None, [[], []])


@pytest.mark.parametrize("existing", (True, False))
def test_suppress_shell_error_and_never_touch_existing_output(monkeypatch, tmp_path, capsys, existing):
    def fail(*args):
        if existing:
            pytest.fail("experiment started")
        raise RuntimeError("private-tool-data")

    monkeypatch.setattr(lab, "reproduce", fail)
    dest = tmp_path / "report"
    if existing:
        dest.write_bytes(b"before")
    with pytest.raises(SystemExit) as stop:
        lab.main(["--source", "a", "--jq16", "b", "--jq171", "c", "--jq181", "d", "--out", str(dest)])
    reply = capsys.readouterr()
    assert stop.value.code == 2 and not reply.out and "private" not in reply.err
    if existing:
        assert dest.read_bytes() == b"before"
    else:
        assert not dest.exists()
