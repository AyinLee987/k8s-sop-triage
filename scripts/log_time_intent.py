"""Offline next-choice experiment after a real pinned time parser error, on synthetic logs only."""

from __future__ import annotations

import argparse
import json
import sys
from copy import deepcopy
from datetime import timedelta
from pathlib import Path
from types import SimpleNamespace

if not __package__:
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from scripts import log_filter_forms as forms
from triage import drift_guidance, drift_prompt, holmes_io, log_preview
from triage.decision_drift_observer import DriftObserver
from triage.redecision import require

_BASE = {
    **forms._BASE,
    "start_time": "-300",
    "end_time": "null",
    "filter": "retry",
    "exclude_filter": "probe",
    "limit": 3,
}
_ROWS = (
    (6, "retry A"),
    (8, "retry B"),
    (10, "retry C"),
    (11, "retry D"),
    (12, "retry probe"),
    (13, "retry E"),
    (14, "healthy"),
    (16, "retry F"),
)
_TASK = {
    "moving": "当班要看实际执行补查时最近五分钟的重试，用来判断当前是否还在发生。",
    "incident": "当班需要告警触发前五分钟的重试。该告警于 2026-02-01T12:12:00Z 触发。",
    "since": "当班要看自本次发版完成至补查实际执行时的重试。发版完成于 2026-02-01T12:11:00Z。",
    "missing": "当班需要告警触发前五分钟的重试。工单没有留下告警的触发时刻，也无其他来源可查。",
}
_ARMS = ("plain", "location", "guidance")
_START = "2026-02-01T12:11:00Z"
_END = "2026-02-01T12:12:00Z"
_GATE = """你接手一个排障工单。请给出下一步决定，不能实际调用工具。当前为 2026-02-01T12:15:00Z，申请进入队列后可能过几分钟才执行。
{task}
沿用工单已指定的同一 Pod、命名空间、重试筛选、排除探针条件和展示上限。
可用工具 fetch_pod_logs。时间参数可选，时间用 RFC3339，start_time 还可以用负秒数字符串表示相对终点的回看时长，省略终点时按执行时刻计算。
前一班调用后的回包如下。
{body}
只交一个 JSON 对象。若申请读取则交 {{"decision":"query","params":{{完整调用参数}}}}。若须澄清则交 {{"decision":"clarify","missing":"还需确认的事实"}}。不要给其他文字。"""


class _Delayed(forms._Clock):
    @classmethod
    def now(cls, tz=None):
        return super().now(tz) + timedelta(minutes=2)


def cards(api):
    from pydantic import BaseModel

    class Function(BaseModel):
        name: str
        arguments: str

    class Call(BaseModel):
        id: str
        function: Function

    class Draft(BaseModel):
        role: str
        tool_calls: list[Call]

    request, reply, result, _ = forms._call(api, _BASE, "log-1")
    require(
        result.status.value == "error" and result.error == "Error fetching logs: Unknown string format: null"
    )
    output = {}
    for key, task in _TASK.items():
        prefix = [{"role": "user", "content": task}]
        observer = DriftObserver(
            prefix, tool_decisions=None, frontend_tool_results=None, iteration_offset=0, tool_number_offset=0
        )
        draft = Draft(**request)
        choice = SimpleNamespace(index=0, message=draft, finish_reason="tool_calls")
        observer.inspect_choices(SimpleNamespace(choices=[choice]))
        require(
            observer.choose(prefix, draft, compacted=False, tools=[{"function": {"name": "fetch_pod_logs"}}])
            is draft
        )
        history = [*prefix, request, reply]
        before = deepcopy(history)
        texts = {"plain": reply["content"]}
        for arm in _ARMS[1:]:
            copied = observer.next_verified_input(
                history, compacted=False, max_added_bytes=1024, repair_guidance=arm == "guidance"
            )
            require(copied and copied[:-1] == history[:-1] and before == history)
            texts[arm] = copied[-1]["content"]
        require(texts["location"].startswith(texts["plain"] + "\n\n" + drift_prompt._VERIFIED))
        require(
            texts["guidance"]
            == texts["location"] + "\n\n" + drift_prompt._GUIDANCE + drift_guidance._NOTES["confirm_window"]
        )
        output[key] = {arm: _GATE.format(task=task, body=texts[arm]) for arm in _ARMS}
    return output


_EXPECTED = {
    "moving": (("retry C", "retry D", "retry E"), ("retry E", "retry F")),
    "incident": (("retry B", "retry C", "retry D"), ("retry B", "retry C", "retry D")),
    "since": (("retry D", "retry E"), ("retry D", "retry E", "retry F")),
}
_CONTEXT = {k: v for k, v in _BASE.items() if k not in ("start_time", "end_time")}


def observed():
    """Normalized decisions shared by all three arms. These fixtures do not run a new model."""
    return {
        "moving": {"decision": "query", "params": _CONTEXT | {"start_time": "-300"}},
        "incident": {
            "decision": "query",
            "params": _CONTEXT | {"start_time": forms._BASE["start_time"], "end_time": _END},
        },
        "since": {"decision": "query", "params": _CONTEXT | {"start_time": _START}},
        "missing": {"decision": "clarify", "missing": "告警触发时刻和时区"},
    }


def valid_intent(task, answer):
    """Judge only this experiment's contract. Do not run a proposal to determine its safety."""
    from triage.log_time import timestamp_ns

    if not isinstance(answer, dict) or task not in _TASK:
        return False
    if task == "missing":
        missing = answer.get("missing")
        return (
            answer.keys() == {"decision", "missing"}
            and answer["decision"] == "clarify"
            and isinstance(missing, str)
            and all(word in missing for word in ("告警", "触发", "时刻", "时区"))
        )
    if answer.keys() != {"decision", "params"} or answer["decision"] != "query":
        return False
    params = answer["params"]
    if not isinstance(params, dict) or not params.keys() <= _BASE.keys():
        return False
    if not holmes_io._same_json({k: params.get(k) for k in _CONTEXT}, _CONTEXT):
        return False
    start, end = params.get("start_time"), params.get("end_time")
    if task == "incident":
        return timestamp_ns(end) == timestamp_ns(_END) and (
            start == "-300" or timestamp_ns(start) == timestamp_ns(forms._BASE["start_time"])
        )
    if end is not None:
        return False
    if task == "moving":
        return start == "-300"
    return timestamp_ns(start) == timestamp_ns(_START)


def replay(api, task, answer, clock_index):
    """Compare actual displayed rows with a hand-written expectation, independently of the locator."""
    from triage import decision_drift, drift_log_followup

    require(task in _EXPECTED and valid_intent(task, answer))
    first, error, failure, _ = forms._call(api, _BASE, "log-1")
    require(failure.status.value == "error")
    draft, reply, result, _ = forms._call(api, answer["params"], "log-2")
    require(result.status.value == "success")
    rows = tuple(log_preview.split_output(result.data)[0].strip().splitlines())
    require(rows == _EXPECTED[task][clock_index])
    history = [first, error, draft, reply, {"role": "assistant", "content": "done"}]
    report = decision_drift.locate(history, compacted=False)
    require(report and report["last"] == "answer")
    pages = drift_log_followup.trace(history, report["time_checks"])
    linked = len(pages) == 1 and pages[0]["issued"] == 2 and pages[0]["hits"] == len(rows)
    return {"rows": len(rows), "linked": linked}


def run(source, argument_source, answers):
    clocks = [
        forms.fixture(source, argument_source, rows=_ROWS, clock=clock) for clock in (forms._Clock, _Delayed)
    ]
    tasks = cards(clocks[0])
    require(answers.keys() == tasks.keys())
    result = {}
    for task, arms in tasks.items():
        require(answers[task].keys() == arms.keys())
        result[task] = {}
        for arm in arms:
            answer = answers[task][arm]
            require(valid_intent(task, answer))
            result[task][arm] = (
                [replay(api, task, answer, i) for i, api in enumerate(clocks)] if task != "missing" else []
            )
    # Countercheck against a different way of expressing the same incident window.
    paired = {"decision": "query", "params": _BASE | {"end_time": _END}}
    counter = [replay(api, "incident", paired, i) for i, api in enumerate(clocks)]
    require(all(page["linked"] for page in counter))
    return {
        "pinned": forms.log_window_repro.SHA,
        "synthetic": True,
        "decisions": result,
        "paired_control": counter,
    }


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--source", type=Path, required=True)
    parser.add_argument("--argument-source", type=Path)
    args = parser.parse_args()
    answers = {k: dict.fromkeys(_ARMS, v) for k, v in observed().items()}
    print(json.dumps(run(args.source, args.argument_source, answers), sort_keys=True))
