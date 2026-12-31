"""Every complete row and citation must stop at the actual eighth batch."""

import json

import pytest

from scripts import column_trace as page


@pytest.fixture(scope="module")
def cases():
    return page.frames()


def test_local_page_is_reproducible(cases):
    text = page.PAGE.read_text(encoding="utf8")
    assert page.render(cases) == text
    public, _ = json.JSONDecoder().raw_decode(text.split("const data=")[1])
    assert public == cases
    assert "http://" not in text and "https://" not in text
    assert (
        len(cases) == 42 and sum(len(row["requests"]) for row in cases.values()) == 523
    )
    assert all(
        1 <= r[0] <= 8 for case in cases.values() for r in case["requests"].values()
    )


def test_each_request_keeps_its_tool_and_position(cases):
    totals = [0] * 4
    for case in cases.values():
        assert sorted(case["services"]) == page.setup.inp.NAMES
        for service in case["services"].values():
            for i, portion, *_ in service["rs"]:
                assert case["requests"][str(i)][1] == "jq" and portion in (0, 1, 2)
            for i, *_ in service["metrics"]:
                assert case["requests"][str(i)][1] == "metrics"
            for col, k in enumerate(page.setup.ARMS):
                totals[col] += int(service["status"][k][0] == "matched")
    assert totals == [0, 0, 0, 12]
    assert (
        sum(len(s["rs"]) for c in cases.values() for s in c["services"].values()) == 506
    )
    assert (
        sum(len(s["metrics"]) for c in cases.values() for s in c["services"].values())
        == 627
    )
    assert (
        sum(
            sum(r[1] == 2 for r in s["rs"])
            for c in cases.values()
            for s in c["services"].values()
        )
        == 78
    )


def test_partial_records_do_not_fill_configuration_gaps(cases):
    first = cases["FL08-r1"]["services"]["cartservice"]
    assert first["metrics"] == [[4, 1, 17, 159, 30, 30]]
    assert [row[:2] for row in first["rs"]] == [[7, 1], [7, 0]]
    assert first["status"] == {
        "A": ["cut"],
        "B": ["cut"],
        "C": ["disconnected", 300, 30, "adjacent"],
        "D": ["matched", 300, 30, "adjacent"],
    }
    assert cases["FL08-r2"]["services"]["cartservice"]["status"]["D"] == ["no_count"]
    assert cases["FV08-r3"]["pages"]["11"][:2] == [0, 18]
    assert not any(row["metrics"] for row in cases["FL06-r3"]["services"].values())
    assert any(
        len(row["metrics"]) == 2 for row in cases["FL05-r2"]["services"].values()
    )


def test_changed_request_table_is_rejected():
    text = page.trace.PAGE.read_text(encoding="utf8")
    with pytest.raises(ValueError):
        page.request_index(text.replace('"batches":[[[1,', '"batches":[[[2,', 1))


def test_displayed_decisions_are_the_frozen_eight_per_report(cases):
    from scripts import column_result as r

    obj = r.verified()
    plan = page.setup.verified()
    actual = page.setup.values(obj["block"], plan)
    assert len(plan["jobs"]) == 336
    for k, row in cases.items():
        assert sorted(row["votes"]) == sorted(r.score.RUNS)
        for code, refs in row["votes"].items():
            assert actual[k][code] == (None if refs is None else list(refs))
            if refs:
                assert all(str(i) in row["requests"] for i in refs.values())
        assert set(row["truth"]) <= set(row["services"])
    for arm in page.setup.ARMS:
        keys = sorted(
            k
            for k, row in cases.items()
            if all(set(row["votes"][arm + s] or {}) == set(row["truth"]) for s in "12")
        )
        assert keys == obj["comparison"]["arms"][arm]["exact_cases"]
