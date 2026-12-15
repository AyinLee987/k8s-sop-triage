"""Synthetic records only. No cluster, historical answer or real log is needed for these checks."""

import csv
import json

import pytest

from scripts import trajectory_cost as cost

SECRET = "SENSITIVE_TEST_SENTINEL"
LOG = "fetch_pod_logs"
POD = {"namespace": "ns", "pod_name": "pod", "container": "c"}


def result(
    body=SECRET, params=None, status="success", name=LOG, size=10, *, partial=False
):
    return {
        "tool_name": name,
        "result": {
            "params": POD if params is None else params,
            "status": status,
            "data": body,
        },
        "size": size,
        "visible": "omitted" if partial else body,
    }


def fixture(*turns):
    """Reverse response order within each turn to exercise id-based alignment."""
    messages = [
        {"role": "system", "token_count": 2, "content": SECRET},
        {"role": "user", "token_count": 3, "content": SECRET},
    ]
    calls, tools_tokens = [], 0
    for batch in turns:
        requests, responses = [], []
        for item in batch:
            token = f"{SECRET}-{len(calls)}"
            name = item["tool_name"]
            calls.append(
                {"tool_call_id": token, "tool_name": name, "result": item["result"]}
            )
            requests.append(
                {"id": token, "function": {"name": name, "arguments": SECRET}}
            )
            responses.append(
                {
                    "role": "tool",
                    "name": name,
                    "tool_call_id": token,
                    "token_count": item["size"],
                    "content": f"{token}\n{item['visible']}",
                }
            )
            tools_tokens += item["size"]
        messages.append(
            {
                "role": "assistant",
                "token_count": 4,
                "tool_calls": requests,
                "content": SECRET,
            }
        )
        messages.extend(reversed(responses))
    messages.append({"role": "assistant", "token_count": 99, "content": SECRET})
    last = {
        "prompt_tokens": 40,
        "cached_tokens": 35,
        "completion_tokens": 9,
        "reasoning_tokens": 8,
        "total_tokens": 49,
    }
    return {
        "num_llm_calls": len(turns) + 1,
        "num_compactions": 0,
        "messages": messages,
        "tool_calls": calls,
        "metadata": {"usage": last, "tokens": {"tools_tokens": tools_tokens}},
        "prompt_tokens": 100,
        "cached_tokens": 78,
        "completion_tokens": 22,
        "reasoning_tokens": 16,
        "total_tokens": 122,
    }


def test_history_weighting_parallel_and_last_call():
    record = fixture(
        [result(size=20), result(size=50)], [result(size=7, status="error")]
    )
    usage, rows = cost.audit(record, horizon=1)
    assert [(r["call"], r["turn"], r["uses"]) for r in rows] == [
        (2, 1, 2),
        (1, 1, 2),
        (3, 2, 1),
    ]
    assert [
        (r["tokens_once"], r["exposure"], r["reused"], r["past_horizon"]) for r in rows
    ] == [
        (50, 100, 50, 50),
        (20, 40, 20, 20),
        (7, 7, 0, 0),
    ]
    assert rows[1]["body_same_turn"] == 1 and rows[1]["prior_body"] == 2
    assert usage["tool_turns"] == 2 and usage["multi_tool_turns"] == 1
    assert usage["tool_exposure"] == 147
    assert usage["message_exposure"] == 147 + (2 + 3) * 3 + 4 * 3
    assert usage["last_tool_context"] == 77 and usage["tool_context_mismatches"] == 0
    assert usage["uncached_input"] == 22 and usage["last_uncached_input"] == 5
    assert usage["total_tokens"] == 122 and usage["last_total_tokens"] == 49
    assert not any(r["past_horizon"] for r in cost.audit(record, horizon=2)[1])
    assert all(
        r["past_horizon"] == r["exposure"] for r in cost.audit(record, horizon=0)[1]
    )
    record["metadata"]["tokens"]["tools_tokens"] += 1
    assert cost.audit(record)[0]["tool_context_mismatches"] == 1


def test_distinguish_identical_visible_result_from_repeated_request_and_failed_retry():
    record = fixture(
        [result(params={"since": "5m", "pod_name": "pod"})],
        [result(params={"since": "1m"})],
        [result(params={"pod_name": "pod", "since": "5m"})],
        [result(params={"since": "1m"}, body="new")],
        [result(params={"since": "1m"}, status="no_data")],
        [result(params={"since": "1m"}, status="error")],
        [result(params={"since": "1m"}, partial=True)],
        [result(params={"since": "1m"}, name="fetch_skill")],
    )
    _, rows = cost.audit(record)
    assert [r["prior_params"] for r in rows] == [0, 0, 1, 2, 2, 2, 2, 0]
    assert [r["prior_body"] for r in rows] == [0, 1, 1, 0, 0, 0, 0, 0]
    assert [r["prior_pair"] for r in rows] == [0, 0, 1, 0, 0, 0, 0, 0]
    assert [r["matched"] for r in rows] == [1, 1, 1, 1, 0, 0, 0, 1]
    assert not any(r["body_same_turn"] for r in rows)


def test_log_overlap_exact_timestamp_scoped_multiset():
    stamp = "2000-01-01T01:00:00Z"
    line = json.dumps({"time": stamp, "payload": "中文"}, ensure_ascii=False)
    noise = "\nplain\n{broken}\n{}\n" + json.dumps({"time": "01:00:00"})
    record = fixture(
        [result(line + noise)],
        [result(line, {**POD, "since": "1m"})],
        [result("\n".join([line] * 3))],
        [result(line.replace("00Z", "42Z"))],
        [result(line + " ")],
        [result(line, {**POD, "namespace": "elsewhere"})],
        [result(line, {**POD, "pod_name": "other"})],
        [result(line, {**POD, "container": "other"})],
        [result(line, {"pod_name": "pod"})],
        [result(line, name="kubernetes_jq_query")],
    )
    _, rows = cost.audit(record)
    assert [r["json_lines"] for r in rows] == [1, 1, 3, 1, 1, 1, 1, 1, 0, 0]
    assert [r["repeated_json_lines"] for r in rows] == [0, 1, 1, 0, 0, 0, 0, 0, 0, 0]
    assert rows[2]["repeated_json_bytes"] == len(line.encode("utf-8"))
    assert rows[2]["json_bytes"] == 3 * rows[2]["repeated_json_bytes"]


@pytest.mark.parametrize(
    "field, value",
    [
        ("num_compactions", 1),
        ("num_llm_calls", 0),
        ("num_llm_calls", 9),
        ("completion_tokens", True),
        ("reasoning_tokens", 23),
        ("cached_tokens", 101),
        ("total_tokens", 1),
    ],
)
def test_reject_inconsistent_counters(field, value):
    with pytest.raises(ValueError):
        cost.audit({**fixture([result()]), field: value})


def test_reject_invalid_metadata_horizon_or_history():
    record = fixture([result()])
    with pytest.raises(ValueError):
        cost.audit(record, horizon=-1)
    record["metadata"]["usage"]["cached_tokens"] = 41
    with pytest.raises(ValueError):
        cost.audit(record)
    record = fixture([result()])
    record["tool_calls"].append(record["tool_calls"][0])
    with pytest.raises(ValueError):
        cost.audit(record)
    record = fixture([result()])
    record["messages"][3]["name"] = SECRET
    with pytest.raises(ValueError):
        cost.audit(record)
    record["messages"].pop(3)
    with pytest.raises(ValueError):
        cost.audit(record)


def test_cohort_cli_whitelist_redaction_determinism(tmp_path, capsys):
    src = tmp_path / "source"
    src.mkdir()
    record = fixture(
        [result(name="fetch_skill", params={SECRET: SECRET})],
        [result(name=SECRET, status=SECRET)],
        [result(json.dumps({"time": "2000-01-01T01:00:00Z", "message": SECRET}))],
    )
    for name in cost.FILES:
        (src / name).write_text(json.dumps(record))
    (src / "unrelated.json").write_text("invalid JSON")
    a, b = tmp_path / "a", tmp_path / "b"
    for out in (a, b):
        assert cost.main([str(src), "--out", str(out)]) == 0
        assert SECRET not in capsys.readouterr().out
    assert {p.name for p in a.iterdir()} == {"summary.json", "calls.csv", "report.md"}
    for path in a.iterdir():
        assert path.read_bytes() == (b / path.name).read_bytes()
        assert SECRET not in path.read_text(encoding="utf-8")
    report = json.loads((a / "summary.json").read_bytes())
    assert report["runs"] == 24 and report["skill_bodies"] == {
        "total": 24,
        "distinct": 1,
    }
    assert (
        report["all_tools"]["prior_pair_calls"] == 0
        and report["all_tools"]["repeated_json_lines"] == 0
    )
    assert report["tools"]["other"]["other"] == 24
    with (a / "calls.csv").open(encoding="utf-8") as stream:
        assert len(list(csv.DictReader(stream))) == 72
    with pytest.raises(SystemExit):
        cost.main([str(src), "--out", str(a)])
    (src / cost.FILES[0]).unlink()
    with pytest.raises(ValueError):
        cost.analyze(src)


def test_cli_single_and_reject_unknown_sources_or_sensitive_error(tmp_path, capsys):
    path = tmp_path / cost.FILES[0]
    path.write_text(json.dumps(fixture([result()], [result()])))
    report, rows = cost.analyze(path)
    assert report["runs"] == 1 and rows[0]["run"] == path.stem
    assert f"| {path.stem} | 2 | {LOG} | success | 1 | 1 |" in cost.markdown(
        report, rows
    )
    bad = tmp_path / "FL01-r1.json"
    bad.write_bytes(path.read_bytes())
    with pytest.raises(ValueError):
        cost.analyze(bad)
    record = fixture([result()])
    record["messages"][2]["tool_calls"][0]["id"] = SECRET
    path.write_text(json.dumps(record))
    out = tmp_path / "no"
    with pytest.raises(SystemExit) as exc:
        cost.main([str(path), "--out", str(out)])
    assert exc.value.code == 2 and not out.exists()
    assert SECRET not in capsys.readouterr().err
