"""Synthetic stage contracts. No installed Holmes, model, cluster or source checkout."""

import json
from collections import Counter
from types import SimpleNamespace

import pytest

from scripts import log_stages_repro as replay


def _counts(case):
    # An independent oracle for the fixture's literal words and closed whole second.
    included = [(t, m) for t, m in case.rows if not case.include or case.include in m]
    kept = [(t, m) for t, m in included if not case.exclude or case.exclude not in m]
    after_time = [t for t, _ in kept if not case.window or t is None or 0 <= t <= 1000]
    return (
        len(case.rows),
        len(included),
        len(kept),
        len(after_time),
        min(len(after_time), case.limit),
    )


@pytest.mark.parametrize(
    "name,expected",
    [
        ("no_text_match", (2, 0, 0, 0, 0)),
        ("exclude_all", (2, 2, 0, 0, 0)),
        ("time_drop", (2, 2, 2, 0, 0)),
        ("time_without_text", (2, 2, 2, 0, 0)),
        ("exclude_only", (2, 2, 1, 0, 0)),
        ("unfiltered", (2, 2, 2, 2, 2)),
        ("literal_noop", (2, 1, 1, 0, 0)),
        ("missing_prefix", (2, 2, 2, 1, 1)),
        ("limited", (6, 5, 4, 3, 1)),
        ("empty_source", (0, 0, 0, 0, 0)),
    ],
)
def test_stages_and_single_factor_controls(name, expected):
    case = replay.examples()[name]
    assert _counts(case) == expected
    assert len(replay._input(case).splitlines()) == len(case.rows)
    for key, variant in replay.variants(case):
        changed = {k for k, v in vars(case).items() if v != vars(variant)[k]}
        assert (
            changed
            == {
                "baseline": set(),
                "without_filter": {"include"},
                "without_exclude_filter": {"exclude"},
                "without_time": {"window"},
            }[key]
        )
        assert replay._input(variant) == replay._input(case)
    if name == "literal_noop":
        assert case.exclude == "null"
        assert _counts(dict(replay.variants(case))["without_exclude_filter"]) == expected


def test_pair_has_equal_baseline_counts_but_opposite_effects():
    a, b = (replay.examples()[key] for key in replay.PAIR)
    assert _counts(a) == _counts(b) == (3, 2, 1, 0, 0)
    lines = [replay._input(case).splitlines() for case in (a, b)]
    assert lines[0] != lines[1]
    for column in (
        1,
        2,
    ):  # Same multiset of container times and same multiset of exact payloads.
        first, second = (Counter(line.split(" ", 2)[column] for line in raw) for raw in lines)
        assert first == second
    for key, expected in (
        ("without_exclude_filter", [1, 0]),
        ("without_filter", [0, 1]),
        ("without_time", [1, 1]),
    ):
        assert [_counts(dict(replay.variants(case))[key])[-1] for case in (a, b)] == expected


def _blank_page():
    rule = "=" * 80
    return f"""{rule}
LOG QUERY METADATA
{rule}
Total logs found before filtering: 3
     → Matched: 2 logs (66.7% of total)
     → Excluded: 1 logs
     → Remaining: 0 logs
Display: Showing all 0 filtered logs
Result: No logs matched your filters
{rule}"""


def test_public_page_contract_and_post_time_remaining():
    def fake_fetch(tool, params):
        assert not tool._fetch_kubectl_logs(params, previous=True).logs
        rows = tool._fetch_kubectl_logs(params, previous=False).logs
        assert len(rows) == 3
        return SimpleNamespace(status="no_data", data=_blank_page())

    api = SimpleNamespace(
        add_metadata=SimpleNamespace(__globals__={}),
        fetch_pod_logs=fake_fetch,
        _parse_kubectl_logs=lambda _, lines: SimpleNamespace(logs=lines.splitlines()),
        filter_logs=lambda *_: ([], 0, False, False, 1, 1),
        FetchPodLogsParams=SimpleNamespace,
    )
    a, b = (replay.examples()[key] for key in replay.PAIR)
    page = replay.render(api, a)
    assert page == replay.render(api, b)
    assert api.add_metadata.__globals__ == {}
    params, status, text = page
    assert params == {
        "namespace": "boutique",
        "pod_name": "frontend-synthetic",
        "start_time": replay.pinned._at(0),
        "end_time": replay.pinned._at(1000),
        "filter": "error",
        "exclude_filter": "null",
        "limit": a.limit,
    }
    view = replay._measure(api, page, a)
    assert view["after_text"] == view["removed_by_time"] == 1
    assert view["before_limit"] == view["shown"] == 0
    assert "occurrence" not in json.dumps(view)
    with pytest.raises(ValueError):
        replay._measure(api, (params, status, text.replace("Remaining: 0", "Remaining: 1")), a)


def test_unverified_source_cannot_emit_a_report(tmp_path, capsys):
    with pytest.raises(SystemExit) as exc:
        replay.main(["--source", str(tmp_path)])
    assert exc.value.code == 2 and not capsys.readouterr().out
