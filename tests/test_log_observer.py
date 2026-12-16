"""Small in-memory double for testing the observation boundary without an upstream checkout."""

from types import SimpleNamespace
from unittest.mock import Mock, patch

import pytest
from test_log_stages import ARGS, page

from triage import log_observer as observer

TimeFilter = SimpleNamespace


def filter_logs(logs, params):
    if params.args["start_time"]:
        TimeFilter(start_ms=1, end_ms=1000)
    return [], 0, False, False, len(logs), 0


def fetch_pod_logs(self, params):
    params.calls += 1
    history = self._fetch_kubectl_logs(params, previous=True)
    if params.extra:
        self._fetch_kubectl_logs(params, previous=True)
    current = self._fetch_kubectl_logs(params, previous=False)
    logs = history.logs + current.logs
    filter_logs(logs, params)
    return params.result


def sample(**changes):
    args, body = page(total=1, matched=0, excluded=0, **changes)
    answer = SimpleNamespace(data=body, status="no_data", params=args.copy(), return_code=0)
    params = SimpleNamespace(args=args, model_dump=args.copy, calls=0, result=answer, extra=False)

    def branch(logs):
        return SimpleNamespace(logs=logs, error=None, return_code=0, has_multiple_containers=False)

    previous = branch([])
    current = branch([SimpleNamespace(content="private row", timestamp_ms=800)])
    sources = {True: previous, False: current}
    read = Mock(side_effect=lambda request, previous: sources[previous])
    return SimpleNamespace(_fetch_kubectl_logs=read), params, sources


def checked(tool, params):
    answer, report = observer.profile(fetch_pod_logs, tool, params)
    assert params.calls == 1 and tool._fetch_kubectl_logs.call_count == 2 + params.extra
    assert answer is params.result
    return report


@pytest.mark.parametrize("bounded", [True, False])
def test_only_aggregate_private_note_is_attached(bounded):
    tool, params, sources = sample(start_time="-60" if bounded else None, multi=True)
    sources[False].has_multiple_containers = True
    result = checked(tool, params)
    assert result["check"] == "include" and result["multiple_containers"]
    assert (result["inside"], result["unbounded"]) == (int(bounded), int(not bounded))
    description = observer.describe(result)
    assert "多容器" in description and "多容器" not in str(result)
    for name in ("private row", ARGS["pod_name"], ARGS["filter"], "boutique"):
        assert name not in str(result) + description


@pytest.mark.parametrize(
    "field,bad",
    [
        ("error", 0),
        ("error", {}),
        ("return_code", False),
        ("return_code", 1),
        ("status", "success"),
        ("data", "mismatched"),
        ("params", {**ARGS, "filter": "new"}),
    ],
)
def test_outer_reply_must_match(field, bad):
    tool, params, _ = sample()
    setattr(params.result, field, bad)
    assert checked(tool, params) is None


@pytest.mark.parametrize("branch", [True, False])
def test_unverified_source_is_never_silently_treated_as_complete(branch):
    tool, params, sources = sample()
    sources[branch].return_code = None
    if not branch:
        params.result.return_code = None
    note = checked(tool, params)
    if branch:
        assert note["check"] == "include" and "上一个" in observer.describe(note)
    else:
        assert note["check"] == "source" and "inside" not in note and "当前容器" in observer.describe(note)


def test_diagnostics_never_try_to_recover_by_reading_again():
    tool, params, _ = sample()
    params.extra = True
    assert checked(tool, params) is None
    tool, params, _ = sample()
    with patch.object(observer.log_filter_counts, "observe_empty", side_effect=RuntimeError):
        assert checked(tool, params) is None
    tool, params, _ = sample()
    params.model_dump = Mock(side_effect=ValueError)
    assert checked(tool, params) is None
    tool, params, _ = sample()
    with patch(__name__ + ".TimeFilter", return_value=object()):
        assert checked(tool, params) is None
    assert observer.describe(None) == ""


def test_do_not_repeat_a_dispatch_that_raised():
    tool, params, _ = sample()
    tool._fetch_kubectl_logs.side_effect = RuntimeError("unavailable")
    with pytest.raises(RuntimeError, match="unavailable"):
        observer.profile(fetch_pod_logs, tool, params)
    assert params.calls == tool._fetch_kubectl_logs.call_count == 1


def test_missing_clock_is_separate_from_both_text_conditions():
    tool, params, sources = sample()
    sources[False].logs.append(SimpleNamespace(content="private row", timestamp_ms=None))
    params.result.data = page(total=2, matched=0, excluded=0)[1]
    note = checked(tool, params)
    assert note["bypassed"] == 1 and note["groups"]["include"] == 1
    assert "只覆盖" in observer.describe(note)
