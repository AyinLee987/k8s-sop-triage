"""Synthetic pages only. No upstream checkout or optional dependencies required."""

import json
from datetime import datetime
from types import SimpleNamespace

import pytest
from test_log_stages import BAR, page

from scripts import log_empty_controls as controls


def _clock(stamp):
    return datetime.fromisoformat(stamp).timestamp() * 1000


def _parse(_, lines):
    logs = []
    for line in lines.splitlines():
        stamp, _, payload = line.partition("] ")[2].partition("{")
        ms = _clock(stamp.strip()) if stamp else None
        logs.append(SimpleNamespace(content="{" + payload, timestamp_ms=ms))
    return SimpleNamespace(logs=logs)


def _filter(logs, params):
    # Independent oracle for the fixture's literal words and whole-second truncation.
    included = [r for r in logs if params.filter in json.loads(r.content)["message"]]
    kept = [r for r in included if not params.exclude_filter or params.exclude_filter not in r.content]
    lo, hi = (_clock(t) // 1000 * 1000 for t in (params.start_time, params.end_time))
    visible = [r for r in kept if r.timestamp_ms is None or lo <= r.timestamp_ms <= hi]
    return (
        visible[-params.limit :],
        len(visible),
        False,
        False,
        len(logs) - len(included),
        len(included) - len(kept),
    )


def _fetch(tool, params):
    assert not tool._fetch_kubectl_logs(params, previous=True).logs
    logs = tool._fetch_kubectl_logs(params, previous=False).logs
    rows, count, _, _, removed, excluded = _filter(logs, params)
    _, text = page(len(logs), len(logs) - removed, excluded, **vars(params))
    if not rows:
        return SimpleNamespace(status="no_data", data=text)
    header = text.partition("Display:")[0].replace("Remaining: 0", f"Remaining: {count}")
    if len(rows) < count:
        display = f"latest {len(rows)} of {count} filtered logs ({count - len(rows)} omitted)"
    else:
        display = f"all {count} " + ("filtered " if count != len(logs) else "") + "logs"
    body = "\n".join(r.content for r in rows)
    return SimpleNamespace(status="success", data=f"{body}{header}Display: Showing {display}\n{BAR}")


@pytest.fixture
def api(monkeypatch):
    fake = SimpleNamespace(
        fetch_pod_logs=_fetch,
        _parse_kubectl_logs=_parse,
        filter_logs=_filter,
        FetchPodLogsParams=SimpleNamespace,
        add_metadata=SimpleNamespace(__globals__={}),
    )
    monkeypatch.setattr(controls.pinned, "_load", lambda _: fake)
    return fake


def test_only_the_named_factors_change():
    changes = {
        "baseline": set(),
        "expand": {"span"},
        "raise_limit": {"limit"},
        "remove_exclude": {"exclude"},
        "change_include": {"include"},
        "change_include_and_expand": {"include", "span"},
        "new_input": {"rows"},
        "expand_new_input": {"rows", "span"},
    }
    for variants in controls._controls().values():
        first, initial, _ = variants["baseline"]
        for key, (case, span, _) in variants.items():
            delta = {k for k, value in vars(first).items() if value != vars(case)[k]}
            if span != initial:
                assert span[0] <= initial[0] < initial[1] <= span[1]
                delta.add("span")
            assert delta == changes[key]
            if "rows" in delta:
                assert case.rows[:-1] == first.rows


def test_same_inputs_and_changed_snapshot_are_separate_controls(api):
    report = controls.reproduce(None)
    assert report == controls.reproduce(None)
    assert report["calls"] == 22 and report["synthetic"] is True
    cases = report["cases"]
    first = cases["include_zero"]
    assert [first[k]["shown"] for k in ("baseline", "expand", "raise_limit", "remove_exclude")] == [0] * 4
    change = first["change_include"]
    assert (change["total"], change["after_include"], change["excluded"]) == (3, 3, 1)
    assert (change["before_limit"], change["shown"], change["omitted"]) == (2, 1, 1)
    for key in ("new_input", "expand_new_input"):
        assert first[key]["added_rows"] == first[key]["shown"] == 1
    blocked = cases["exclude_all"]
    assert blocked["baseline"]["stage"] == blocked["expand"]["stage"] == "exclude"
    assert blocked["remove_exclude"]["shown"] == 1
    assert api.add_metadata.__globals__ == {}


def test_widening_is_not_identifiable_from_the_empty_page_alone(api):
    report = controls.reproduce(None)
    cases = report["cases"]
    a, b = (cases[key] for key in report["identical_baseline"])
    assert a["baseline"] == b["baseline"]
    assert a["baseline"]["window_ms"] == [500, 830]
    assert a["baseline"]["stage"] == "time"
    assert a["expand"]["window_ms"] == b["expand"]["window_ms"] == [0, 1000]
    assert [a["expand"]["shown"], b["expand"]["shown"]] == [1, 0]
    short = cases["same_second_include"]
    assert short["expand"]["stage"] == "include"
    assert short["change_include"]["stage"] == "time"
    assert short["change_include_and_expand"]["shown"] == 1
    assert cases["missing_clock"]["baseline"]["shown_without_prefix_time"] == 1


@pytest.mark.parametrize("damage", ["clock", "count"])
def test_full_baseline_and_independent_counts_are_checked(api, damage):
    def tampered(tool, params):
        reply = _fetch(tool, params)
        if tool._fetch_kubectl_logs(params, False).logs[0].timestamp_ms == _clock(
            controls.pinned._at(1612)
        ):
            reply.data = reply.data.replace("T00:00:00Z", "T00:00:01Z")
        return reply

    if damage == "clock":
        api.fetch_pod_logs = tampered
        reason = "initial tool pages"
    else:
        api.filter_logs = lambda *args: ([], 0, False, False, 0, 0)
        reason = "inconsistent pinned stages"
    with pytest.raises(ValueError, match=reason):
        controls.reproduce(None)


def test_cli_writes_only_aggregates_and_refuses_existing_output(api, tmp_path, capsys):
    output = tmp_path / "controls.json"
    args = ["--source", str(tmp_path), "--out", str(output)]
    assert controls.main(args) == 0
    text = output.read_text(encoding="utf8")
    assert json.loads(text) == controls.reproduce(None)
    assert json.loads(capsys.readouterr().out) == {"cases": 6, "calls": 22}
    for token in ("frontend-synthetic", "occurrence", "error retry", "LOG QUERY METADATA", "T00:"):
        assert token not in text
    with pytest.raises(SystemExit):
        controls.main(args)
    assert output.read_text(encoding="utf8") == text


def test_missing_pinned_files_fail_before_output(tmp_path, capsys):
    output = tmp_path / "controls.json"
    with pytest.raises(SystemExit) as exc:
        controls.main(["--source", str(tmp_path), "--out", str(output)])
    captured = capsys.readouterr()
    assert exc.value.code == 2 and not output.exists() and not captured.out
    assert str(tmp_path) not in captured.err
