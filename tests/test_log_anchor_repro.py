"""Synthetic fixed display pages. No Holmes installation, model or cluster."""

import json
from types import SimpleNamespace

import pytest

from scripts import log_anchor_repro as replay
from triage.request_sample import completions


def _page(lines, ids, omitted=0):
    """Render independently supplied visible row numbers in the pinned footer shape."""
    block = "=" * 80
    n = len(ids)
    display = f"all {n} filtered logs"
    if omitted:
        display = f"latest {n} of {n + omitted} filtered logs ({omitted} omitted)"
    body = [lines[i].split(" ", 2)[2] for i in ids]
    data = "\n".join(
        [
            *body,
            block,
            "LOG QUERY METADATA",
            block,
            f"Total logs found before filtering: {len(lines)}",
            f"Display: Showing {display}",
            block,
        ]
    )
    return SimpleNamespace(status="success" if ids else "no_data", data=data)


def _score(name, ids, *, moving=False, checkout=False, omitted=0):
    case = replay.CASES[name]
    lines = replay._stream(case)
    return replay._score(
        case, lines, _page(lines, ids, omitted), moving=moving, checkout=checkout
    )


def test_known_final_poll_identities_and_clock_controls():
    for case in replay.CASES.values():
        # Monitor starts at CRI since-time, ends when the Pod was read.
        assert case.truth() == {
            i
            for i, (t, _) in enumerate(replay.STREAM)
            if t + case.container_ahead_s >= 0 and t <= case.cutoff_s
        }
        lines = replay._stream(case)
        rows = [line.split(" ", 2)[2] for line in lines]
        parsed = dict(completions("\n".join(rows)))
        assert len(parsed) == len(rows) and all(parsed.values())
        for i, payload in enumerate(rows):
            assert json.loads(payload)["http.req.id"] == f"synthetic-{i}"
    # Poll cutoff and display limit change neither the log text nor the query clock.
    assert replay._stream(replay.CASES["delayed"]) == replay._stream(
        replay.CASES["early_poll_cut"]
    )
    assert replay._stream(replay.CASES["delayed"]) == replay._stream(
        replay.CASES["latest_two"]
    )


def test_moving_and_fixed_tie_then_trade_places():
    sample = range(1, 10)
    assert _score("immediate", sample, moving=True) == _score("immediate", sample)
    fixed = _score("delayed", sample)
    delayed = _score("delayed", range(2, 13), moving=True)
    assert fixed["all"]["recall"] == fixed["all"]["precision"] == 1
    assert delayed["all"] == {
        "tp": 8,
        "fp": 3,
        "fn": 1,
        "recall": 0.8889,
        "precision": 0.7273,
    }
    assert delayed["checkout"]["fp"] == 2
    assert _score("application_ahead", range(2, 13), moving=True) == delayed
    assert _score("container_ahead", sample, moving=True) == fixed
    assert _score("container_ahead", range(1, 5))["all"]["fn"] == 5
    assert _score("early_poll_cut", sample)["all"]["fp"] == 5
    assert _score("after_window", (), moving=True)["all"]["precision"] is None


def test_latest_cap_and_path_scope_have_different_costs():
    tail = _score("latest_four", [6, 7, 8, 9], omitted=5)
    orders = _score("latest_four", [1, 3, 5], checkout=True)
    assert tail["checkout"]["tp"] == 0 and tail["checkout"]["precision"] is None
    assert orders["checkout"]["tp"] == 3 and orders["all"]["fn"] == 6
    fewer = _score("latest_two", [3, 5], checkout=True, omitted=1)
    assert fewer["checkout"]["fn"] == fewer["omitted_by_limit"] == 1
    assert (
        _score("latest_two", [10, 12], moving=True, checkout=True, omitted=2)[
            "checkout"
        ]["fp"]
        == 2
    )


def test_query_arms_share_the_same_backend_and_restore_the_private_clocks():
    case = replay.CASES["delayed"]
    lines = replay._stream(case)
    calls = []
    clock = SimpleNamespace(__globals__={})

    class Fetch:
        def __init__(self):
            self.__globals__ = {}

        def __call__(self, backend, params):
            now = clock.__globals__["time"].time()
            assert (
                self.__globals__["datetime"].now(replay.pinned.BASE.tzinfo).timestamp()
                == now
            )
            assert now - replay.pinned.BASE.timestamp() == 210
            assert backend._fetch_kubectl_logs(params, previous=True) == ""
            assert (
                backend._fetch_kubectl_logs(params, previous=False).splitlines()
                == lines
            )
            assert params.limit == case.limit
            calls.append((params.start_time, params.end_time, params.filter))
            return _page(
                lines,
                [range(2, 13), [3, 5, 10, 12], range(1, 10), [1, 3, 5]][len(calls) - 1],
            )

    api = SimpleNamespace(
        FetchPodLogsParams=SimpleNamespace,
        fetch_pod_logs=Fetch(),
        process_timestamps_to_int=clock,
        _parse_kubectl_logs=lambda _, text: text,
    )
    result = replay.run_case(api, case)
    assert not clock.__globals__ and not api.fetch_pod_logs.__globals__
    assert calls == [
        (start, end, query)
        for start, end in (
            ("-180", None),
            (replay.pinned._at(0), replay.pinned._at(180000)),
        )
        for query in ("request complete", "/cart/checkout")
    ]
    output = json.dumps(result)
    assert "synthetic-" not in output and replay.pinned._at(0) not in output


def test_bad_rows_changed_counts_and_missing_sources_fail_closed(tmp_path, capsys):
    for ids in ([6, 7, 8, 8], [6, 7, 8, 10]):
        with pytest.raises(ValueError):
            _score("latest_four", ids, omitted=5)
    with pytest.raises(ValueError):
        _score("latest_four", [6, 7, 8, 9], omitted=4)
    with pytest.raises(SystemExit) as exc:
        replay.main(["--source", str(tmp_path)])
    assert exc.value.code == 2 and not capsys.readouterr().out
