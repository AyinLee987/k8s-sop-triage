"""Exercise the harness with independent doubles. The CLI loads pinned Holmes."""

import json
from types import SimpleNamespace

import pytest

from scripts import log_repeat_controls as controls

PRIVATE = "synthetic-text-never-reported"


def _api(seen, defect=None):
    counts = SimpleNamespace(errors=0)

    def structured_type(*, status, params, error=None, data=None):
        return SimpleNamespace(status=SimpleNamespace(value=status), params=params, error=error, data=data)

    def fetch(params):
        counts.backend_calls += 1
        if defect == "double":
            counts.backend_calls += 1
        saved = dict(params) if defect == "no_defaults" else {"exclude_filter": None, **params}
        return structured_type(status="success", params=saved)

    toolset = SimpleNamespace(fetch_pod_logs=fetch)
    tool = SimpleNamespace(_toolset=toolset)

    def result_type(*, tool_call_id, tool_name, description, result):
        def to_client_dict():
            return {
                "tool_name": tool_name,
                "result": {"params": result.params, "status": result.status.value},
            }

        def to_llm_message():
            prefix = json.dumps([tool_name, tool_call_id, result.params])
            body = result.error + ":\n\n" if result.error else result.data or ""
            if defect == "space" and not result.error:
                body += " "
            if defect == "constant":
                body = "Refusing to run this tool call " + PRIVATE
            return {"tool_call_id": tool_call_id, "role": "tool", "content": prefix + body}

        return SimpleNamespace(
            tool_call_id=tool_call_id,
            tool_name=tool_name,
            description=description,
            result=result,
            to_client_dict=to_client_dict,
            to_llm_message=to_llm_message,
        )

    class Dispatcher:
        tool_executor = SimpleNamespace(get_tool_by_name=lambda name: tool)

        def invoke(self, request, previous, **kwargs):
            assert request.function.name == "fetch_pod_logs"
            sent = json.loads(request.function.arguments)
            seen.append((sent, previous))
            if previous and previous[0]["result"]["params"] == sent and defect != "disabled":
                if defect == "count_refused":
                    counts.backend_calls += 1
                result = structured_type(
                    status="error", params=sent, error="Refusing to run this tool call " + PRIVATE
                )
            else:
                result = toolset.fetch_pod_logs(params=sent)
            return result_type(
                tool_call_id=request.id, tool_name=request.function.name, description=PRIVATE, result=result
            )

    return SimpleNamespace(
        invoke=Dispatcher().invoke, counts=counts, structured_type=structured_type, result_type=result_type
    )


def test_sequential_retries_compare_sent_input_to_saved_params(tmp_path, monkeypatch):
    seen = []
    monkeypatch.setattr(controls.upstream, "load", lambda _: _api(seen))
    result = controls.reproduce(tmp_path)
    assert result["synthetic"] and result["safeguards_enabled"]
    assert len(seen) == 6
    full = seen[0][0]
    assert len(full) == 7 and full["exclude_filter"] is None
    assert seen[1][0] == seen[2][0] == full
    assert seen[3][0]["limit"] > full["limit"]
    assert {**seen[3][0], "limit": full["limit"]} == full
    assert seen[4][0] == seen[5][0] == {k: v for k, v in full.items() if k != "exclude_filter"}
    for (_, before), (_, after) in zip(seen[::2], seen[1::2], strict=True):
        assert before == []
        assert after == [{"tool_name": "fetch_pod_logs", "result": {"params": full, "status": "no_data"}}]

    assert (result["backend_calls"], result["refusals"]) == (5, 1)
    for key, fields, retries, refusals in (
        ("same_seven", 7, 0, 1),
        ("limit_only", 7, 1, 0),
        ("omit_exclude_twice", 6, 1, 0),
    ):
        row = result["cases"][key]
        assert row["initial_status"] == "no_data" and row["initial_backend_calls"] == 1
        assert row["sent_fields"] == row["retry_fields"] == fields and row["saved_fields"] == 7
        assert row["retry_backend_calls"] == retries and row["refusals"] == refusals
        assert row["backend_calls"] == 1 + retries
    assert result["serializer_collision"] == {
        "refusal_status": "error",
        "other_status": "success",
        "same_message": True,
        "same_content": True,
        "one_char_differs": True,
    }
    assert not any(text in json.dumps(result) for text in (PRIVATE, full["pod_name"], "Refusing"))


@pytest.mark.parametrize(
    "defect", ["space", "constant", "double", "no_defaults", "disabled", "count_refused"]
)
def test_fail_closed_on_count_guard_or_exact_content_change(tmp_path, monkeypatch, defect):
    monkeypatch.setattr(controls.upstream, "load", lambda _: _api([], defect))
    with pytest.raises(ValueError):
        controls.reproduce(tmp_path)


def test_new_file_only_and_no_body_in_output(tmp_path, monkeypatch, capsys):
    monkeypatch.setattr(controls.upstream, "load", lambda _: _api([]))
    out = tmp_path / "report.json"
    args = ["--source", str(tmp_path), "--out", str(out)]
    assert controls.main(args) == 0
    report = out.read_bytes()
    assert json.loads(report) == controls.reproduce(tmp_path)
    assert json.loads(capsys.readouterr().out) == {"backend_calls": 5, "refusals": 1}
    with pytest.raises(SystemExit) as exc:
        controls.main(args)
    assert exc.value.code == 2 and out.read_bytes() == report


def test_missing_pinned_source_has_no_report_or_path(tmp_path, capsys):
    out = tmp_path / "unused.json"
    with pytest.raises(SystemExit) as exc:
        controls.main(["--source", str(tmp_path / PRIVATE), "--out", str(out)])
    captured = capsys.readouterr()
    assert exc.value.code == 2 and not out.exists() and not captured.out
    assert PRIVATE not in captured.err
