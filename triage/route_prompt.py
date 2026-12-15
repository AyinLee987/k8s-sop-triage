"""Opt-in V4 learning prompt extension. No tool, second poll, or raw payload in the prompt."""

from __future__ import annotations

from triage import remediate, route_snapshot, symptom_scope, traffic_scope

MODE = "frontend-poll-v1"
HEADER = "【同批前端请求计数】"
_UNAVAILABLE = "本次无法核对各路由计数，缺失值不能当成零。"
_NOTE = (
    "仅统计监控最后一次读取的前端 HTTP 完成记录，按请求号去重。{timing}"
    "加购与查看分开，未配对跳转。"
    "最短与最长为毫秒。阈值列是可重叠的请求数，只有末列同时限定耗时与状态。"
)
_COLUMNS = "方法与路径 | 总数 最短 最长 =100 >100 ≥180 ≥1000 2xx 3xx 4xx 5xx ≥180且5xx"


def section(stats, snapshot):
    """Render only known labels and validated numbers in a stable order."""
    if snapshot is None:
        return HEADER + "\n" + _UNAVAILABLE
    if not route_snapshot.validate(stats, snapshot):
        raise ValueError("invalid route count summary")
    # Preserve the exact previous prompt on archived http-v3 inputs.
    timing = "摘要秒数可能只含轮询等待时间。" if stats["summary_revision"] == traffic_scope.PAGE_SUMMARY else ""
    rows = [HEADER, _NOTE.format(timing=timing), _COLUMNS]
    for route in route_snapshot.ROUTES:
        row = snapshot["routes"][route]
        values = " ".join(str(row[key]) for key in route_snapshot.FIELDS) if row["n"] else "0 笔"
        rows.append(f"{route} | {values}")
    return "\n".join(rows)


def marked(data):
    """Detect a supplied experiment even when an older index lacks its mode fields."""
    if any(k in data for k in ("route_count_mode", "route_counts", "route_counts_available")):
        return True
    if isinstance(prompt := data.get("prompt"), str) and HEADER in prompt:
        return True
    for key in ("messages", "conversation_history"):
        history = data.get(key)
        if not isinstance(history, list):
            continue
        for message in history:
            if not isinstance(message, dict):
                continue
            if message.get("role") in ("assistant", "tool"):
                break
            if message.get("role") == "user":
                content = message.get("content")
                parts = content if isinstance(content, list) else [content]
                for part in parts:
                    text = part.get("text") if isinstance(part, dict) else part
                    if isinstance(text, str) and HEADER in text:
                        return True
    return False


def _echoes(data, prompt):
    """Wrappers are allowed, but every supplied transcript must preserve the full user input."""
    expected = "\n".join(prompt.splitlines())
    for lines in symptom_scope.initial_inputs(data):
        text = "\n".join(lines)
        if text.count(HEADER) != 1 or text.count(symptom_scope.MARKER) != 1:
            return False
        # A prefix match would allow extra digits in the last count.
        if expected + "\n" not in text + "\n":
            return False
    return True


def valid_record(data):
    """Check the mode, stored counts, and prompt suffix. The archive is still the trust boundary."""
    if (
        not isinstance(data, dict)
        or data.get("route_count_mode") != MODE
        or data.get("prompt_version") != "v4"
        or "route_counts" not in data
        or "route_counts_available" in data
        or not isinstance(stats := data.get("before"), dict)
        or not isinstance(prompt := data.get("prompt"), str)
        or prompt.count(HEADER) != 1
        or prompt.count(symptom_scope.MARKER) != 1
        or not _echoes(data, prompt)
    ):
        return False
    try:
        if stats.get("observation_revision") != traffic_scope.OBSERVATION_REVISION:
            return False
        if not remediate.consistent_observation(stats):
            return False
        summary = remediate.describe(stats, checkout=True)
        return ("监控看到的用户侧情况：" + summary + "\n\n") in prompt and prompt.endswith(
            "\n\n" + section(stats, data["route_counts"])
        )
    except (ValueError, TypeError, KeyError, ArithmeticError, RecursionError, AttributeError):
        return False


def observe(lc, since, *, keep_sample=False, **window):
    """Fan out the same final poll to independent consumers. Never retry an optional capture."""
    snapshot = sample = None

    def keep(stats, rows, body):
        nonlocal snapshot, sample
        try:
            candidate = route_snapshot.capture(stats, rows, body)
            if candidate is not None and route_snapshot.validate(stats, candidate):
                snapshot = candidate
        except Exception:  # noqa: BLE001 - a local summary failure cannot cause a second observation
            snapshot = None
        if keep_sample:
            from triage import sample_match

            try:
                sample = sample_match.Sample(stats, rows, body)
            except Exception:  # noqa: BLE001 - the separate review index can be unavailable independently
                sample = None

    obs = remediate.observe(lc, since, on_sample=keep, **window)
    return obs, sample, snapshot
