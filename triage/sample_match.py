"""Join one final frontend poll to visible Holmes log pages, in memory only."""

from __future__ import annotations

import hashlib
import json
import secrets
import tempfile
from collections import Counter
from pathlib import Path

from triage import (
    checkout_cross,
    remediate,
    route_prompt,
    sample_proof,
    symptom_scope,
    traffic_scope,
    window_exposure,
    window_note,
)
from triage.frontend_failures import visible_log_pages
from triage.holmes_io import history_conflict, read_response
from triage.request_sample import completions, page_completions
from triage.reviewer import digest
from triage.trajectory import observation_events


class Sample:
    """Opaque single-investigation index. No persistent or cross-run request identifiers."""

    __slots__ = ("_key", "_matrix", "_rows", "_stats", "_window")

    def __init__(self, stats, rows, body):
        self._stats = digest(stats)
        self._matrix = checkout_cross.count(rows)
        try:
            self._window = window_exposure.capture(stats, rows, body)
        except Exception:  # noqa: BLE001 - optional timing must not prevent request matching
            self._window = None
        self._key = secrets.token_bytes(32)
        self._rows = {}
        # Historical monitors ignored method and exact end time in deduplication.
        # Verify the complete identity independently on replay.
        parsed = {}
        scope = traffic_scope.recorded_scope({"observed": stats})
        for req, item in completions(body, scope=scope):
            if parsed.setdefault(req, item) != item:
                parsed[req] = None
        for row in rows:
            req = row.request_id
            if not req:
                continue
            item = parsed.get(req)
            if item and (item.path, item.status, item.ms, item.session) != (
                row.path,
                row.status,
                row.took_ms,
                row.session,
            ):
                item = None
            self._rows[self._token(req)] = self._token(item) if item else None

    def _token(self, value):
        data = json.dumps(value, ensure_ascii=True, separators=(",", ":")).encode()
        return hashlib.blake2b(data, key=self._key, digest_size=32).digest()

    def classify(self, req, item, total):
        key = self._token(req)
        if key not in self._rows:
            return "absent" if len(self._rows) == total else "unknown"
        if self._rows[key] is None:
            return "unknown"
        return "matched" if self._rows[key] == self._token(item) else "changed"

    def matches(self, stats):
        return digest(stats) == self._stats


def observe(lc, since, **kwargs):
    """Opt in without changing aggregation, polling times, prompts or the result dictionary."""
    sample = None

    def keep(stats, rows, body):
        nonlocal sample
        try:
            sample = Sample(stats, rows, body)
        except Exception:  # noqa: BLE001 - preserve the successful measurement even on review failure
            # An optional local check must never cause another live observation.
            sample = None

    obs = remediate.observe(lc, since, on_sample=keep, **kwargs)
    return obs, sample


def _measurement(record):
    stats = record.get("observed", record.get("before"))
    if not remediate.consistent_observation(stats) or (
        "summary_revision" in stats and stats["summary_revision"] not in traffic_scope.HTTP_SUMMARIES
    ):
        return None
    marker = symptom_scope.MARKER
    lines = [s[len(marker) :] for s in symptom_scope._user_lines(record) if s.startswith(marker)]
    if len(lines) != 1 or lines[0] not in {remediate.describe(stats, checkout=mode) for mode in (True, False)}:
        return None
    return stats


def _collect(record, events, *, ledger=None):
    # Consider only the body actually delivered to the model. Resolve conflicts
    # across all pages before crediting an earlier page with a match.
    seen, pages = {}, {}
    for event, body, _ in sorted(
        visible_log_pages(record, events, ("frontend",)), key=lambda p: (p[0]["visible_from"], p[0]["call"])
    ):
        call = event["call"]
        pages[call] = {
            "call": call,
            "visible_from": event["visible_from"],
            "matched": 0,
            "absent": 0,
            "changed": 0,
            "unknown": 0,
        }
        entries = page_completions(record, event, body)
        if ledger is not None:
            entries = list(entries)
            ledger.append((event["visible_from"], call, event["target"], entries))
        for req, item in entries:
            if req not in seen:
                seen[req] = (event["target"], item, call if item else None)
                continue
            target, previous, first = seen[req]
            if (target, previous) != (event["target"], item):
                seen[req] = (target, None, first or (call if item else None))
    return seen, pages


_REASONS = {
    "measurement": "初始用户消息中的监控摘要无法与本次采集核对。",
    "trace": "未取得完整且能关联工具调用和返回的调查记录。",
    "frontend": "没有可见且来源明确的前端日志页。",
    "completions": "日志页内没有标识和计时信息齐全的前端完成记录。",
    "missing": "本次排查缺少与原始答复对应的采集核对报告。",
    "ambiguous": "同一份答复出现不同的采集汇总，不能选择其中一份作为本次证据。",
    "invalid": "已保存的核对报告与本次答复或可见调用无法对应。",
}


def _missing(record, reason):
    return {"version": 1, "record_digest": digest(record), "reason": reason}


def inspect(record, sample):
    view = diagnose(record, sample)
    return None if "reason" in view else view


_FIELDS = ("matched", "absent", "changed", "unknown")
_COVERAGE = {"orders": "checkout_attempts", "slow": "slow_180ms", "http_5xx": "http_500"}


def diagnose(record, sample):
    """Retrospective per-call overlap. Distinguish unavailable telemetry from zero overlap."""
    if history_conflict(record):
        return _missing(record, "trace")
    stats = _measurement(record)
    if not stats or not isinstance(sample, Sample) or not sample.matches(stats):
        return _missing(record, "measurement")
    if (events := observation_events(record)) is None:
        return _missing(record, "trace")
    matrix = sample._matrix
    if not checkout_cross.valid(matrix, stats) or not route_prompt.compatible(record, stats, matrix):
        return _missing(record, "measurement")
    ledger = []
    seen, pages = _collect(record, events, ledger=ledger)
    if not pages or not any(first is not None for _, _, first in seen.values()):
        reason = "completions" if pages else "frontend"
        return _with_matrix(_missing(record, reason), matrix)
    matched, subset = Counter(), []
    for req, (_, item, first) in seen.items():
        if first is None:
            continue
        status = sample.classify(req, item, stats["requests"]) if item else "unknown"
        pages[first][status] += 1
        if status == "matched":
            subset.append(item)
            matched["orders"] += item.path == remediate.CHECKOUT
            matched["slow"] += item.ms >= 180
            matched["http_5xx"] += item.status >= 500
    view = _with_matrix(_summary(record, stats, matched, pages), matrix, checkout_cross.count(subset))
    return sample_proof.attach(record, stats, sample, ledger, view)


def _with_matrix(view, matrix, subset=None):
    view = {**view, "version": 2, "matrix": {k: list(v) for k, v in matrix.items()}}
    if subset is not None:
        view["matched_matrix"] = subset
    return view


def _summary(record, stats, matched, pages):
    totals = {k: sum(p[k] for p in pages.values()) for k in _FIELDS}
    return {
        "version": 1,
        "record_digest": digest(record),
        "requests": stats["requests"],
        "unconfirmed": stats["requests"] - totals["matched"],
        **totals,
        "coverage": {key: {"matched": matched[key], "total": stats[field]} for key, field in _COVERAGE.items()},
        "pages": list(pages.values()),
    }


def _coverage_text(view):
    if "reason" in view:
        return "## 未能核对监控样本\n\n" + _REASONS[view["reason"]] + "不能据此判定匹配数为零。\n"
    lines = [
        "## 监控样本与可见日志逐笔核对",
        "",
        (
            f"生成摘要的 {view['requests']} 笔请求中，能与工具日志逐笔匹配 {view['matched']} 笔，"
            f"还有 {view['unconfirmed']} 笔未能确认。"
        ),
        "",
    ]
    if view.get("saved"):
        lines.extend(["取自采集时保存的本地汇总。原始监控样本未保留，本次只核对答复、可见调用和计数。", ""])
    for k, label in (("orders", "下单"), ("slow", "慢请求"), ("http_5xx", "返回 5xx 的请求")):
        pair = view["coverage"][k]
        lines.append(f"- 摘要中的{label}共 {pair['total']} 笔，确认 {pair['matched']} 笔。")
    lines.extend(
        [
            "",
            (
                f"从可见日志一侧看，有 {view['absent']} 笔请求的标识未出现在监控样本中，"
                f"有 {view['changed']} 笔标识相同但内容不同，另有 {view['unknown']} 笔信息不足或相互冲突。"
            ),
            "",
            "| 调用 | 可见轮次 | 匹配 | 样本无此标识 | 同标识不同内容 | 无法核对 |",
            "|---|---|---|---|---|---|",
        ]
    )
    for p in view["pages"]:
        lines.append(
            f"| #{p['call']} | {p['visible_from']} | {p['matched']} | {p['absent']} | {p['changed']} | {p['unknown']} |"
        )
    lines.extend(
        [
            "",
            (
                "按完整轨迹去重后，将请求记在首次出现可读完成行的调用。匹配要求请求、会话、方法、路径、状态、"
                "耗时和结束时间一致。没有可读标识和完成行的请求不计入日志侧。未匹配无法证明请求发生在监控时段之外。"
            ),
        ]
    )
    return "\n".join(lines) + "\n"


def markdown(view):
    text = _coverage_text(view)
    if not (matrix := view.get("matrix")):
        return text
    lines = [
        "",
        "### 监控样本按路由分组",
        "",
        "| 请求范围 | 不足 180 毫秒 | 恰好 180 毫秒 | 超过 180 毫秒 |",
        "|---|---:|---:|---:|",
    ]
    for key, label in (("checkout", "下单"), ("other", "其他接口")):
        a, b, c = matrix[key]
        lines.append(f"| {label} | {a} | {b} | {c} |")
    lines.extend(["", "以上计数来自生成摘要的完整一轮采集，含失败请求。慢请求统计包含恰好 180 毫秒的请求。"])
    return text + "\n".join(lines) + "\n" + sample_proof.markdown(view.get("proof"))


def _different(dest, view):
    try:
        source = dest / "sample.json"
        return source.stat().st_size > 1_000_000 or digest(read_response(source)) != digest(view)
    except (OSError, ValueError, RecursionError):
        return True


def _valid_subset(subset, matrix, seen, matched, total):
    visible = checkout_cross.count(item for _, item, _ in seen.values() if item is not None)
    if not isinstance(subset, dict) or subset.keys() != matrix.keys():
        return False
    for key, cells in subset.items():
        if type(cells) is not list or len(cells) != 3:
            return False
        for n, monitored, shown in zip(cells, matrix[key], visible[key]):
            if type(n) is not int or not 0 <= n <= min(monitored, shown):
                return False
    a, b, c = subset["checkout"]
    d, e, f = subset["other"]
    return (
        a + b + c == matched["orders"] and b + c + e + f == matched["slow"] and a + b + c + d + e + f == total
    )


def window_report(record, view, *, sample=None, directory=None):
    """Derive a separate private timing note only after the ordinary sample checks."""
    if "matrix" not in view or view.get("record_digest") != digest(record):
        return None
    stats = record.get("observed", record.get("before"))
    if directory is not None:
        return window_note.restore(Path(directory) / digest(record), stats, view)
    if not isinstance(sample, Sample) or not sample.matches(stats):
        return None
    return window_note.bind(stats, view, sample._window)


def publish(directory, record, sample):
    """Write private aggregates together under the digest of the original response."""
    view = diagnose(record, sample)
    if "matrix" not in view:
        raise ValueError("sample comparison unavailable")
    root = Path(directory)
    root.mkdir(parents=True, exist_ok=True)
    dest = root / view["record_digest"]
    with tempfile.TemporaryDirectory(dir=root, prefix=".sample-") as tmp:
        stage = Path(tmp) / "ready"
        stage.mkdir()
        (stage / "sample.json").write_text(json.dumps(view, indent=2) + "\n", encoding="utf8", newline="\n")
        (stage / "sample.md").write_text(markdown(view), encoding="utf8", newline="\n")
        timed = window_report(record, view, sample=sample)
        if timed is not None:
            (stage / "window.json").write_text(json.dumps(timed, indent=2) + "\n", encoding="utf8", newline="\n")
            (stage / "window.md").write_text(window_note.markdown(timed), encoding="utf8", newline="\n")
        try:
            if dest.exists() or dest.is_symlink():
                raise FileExistsError("sample report already exists")
            stage.rename(dest)
        except OSError:
            if dest.is_dir() and not dest.is_symlink() and _different(dest, view):
                # Equal transcripts can arise from different unobserved routes. Never
                # silently attach the first run's hidden cross-table to both.
                collision = root / (dest.name + ".ambiguous")
                try:
                    collision.mkdir()
                except FileExistsError:
                    pass
            elif dest.is_dir() and not dest.is_symlink() and window_note.collision(dest, timed):
                # Same parent report, different clocks. Keep the original matching evidence.
                try:
                    window_note.ambiguous(dest).mkdir()
                except FileExistsError:
                    pass
            raise
    return dest


def _check_saved(record, raw):
    """Check structure and conservation against visible rows. Original matches cannot be re-created."""
    stats = _measurement(record)
    events = observation_events(record)
    if not stats or events is None:
        return None
    ledger = []
    seen, pages = _collect(record, events, ledger=ledger)
    counts = Counter(first for _, _, first in seen.values() if first is not None)
    ambiguous = Counter(first for _, item, first in seen.values() if first is not None and not item)
    matrix = raw.get("matrix")
    if raw.get("version") in (2, 3, 4):
        if not checkout_cross.valid(matrix, stats) or not route_prompt.compatible(record, stats, matrix):
            return None
        if not counts:
            reason = "completions" if pages else "frontend"
            expected = _with_matrix(_missing(record, reason), matrix)
            return expected if digest(expected) == digest(raw) else None
    if not counts or len(raw["pages"]) != len(pages):
        return None
    for page, supplied in zip(pages.values(), raw["pages"]):
        values = {key: supplied[key] for key in _FIELDS}
        if any(type(n) is not int or n < 0 for n in values.values()):
            return None
        call = page["call"]
        if sum(values.values()) != counts[call] or values["unknown"] < ambiguous[call]:
            return None
        page.update(values)
    total = sum(p["matched"] for p in pages.values())
    if total > stats["requests"]:
        return None
    # Check the claimed route, latency and error overlap against the original pages.
    visible = {k: Counter() for k in _COVERAGE}
    for _, item, first in seen.values():
        if item and first is not None:
            visible["orders"][first] += item.path == remediate.CHECKOUT
            visible["slow"][first] += item.ms >= 180
            visible["http_5xx"][first] += item.status >= 500
    matched = {key: raw["coverage"][key]["matched"] for key in _COVERAGE}
    for key, n in matched.items():
        possible = stats[_COVERAGE[key]]
        low = sum(
            max(0, p["matched"] + visible[key][call] - (counts[call] - ambiguous[call]))
            for call, p in pages.items()
        )
        high = sum(min(p["matched"], visible[key][call]) for call, p in pages.items())
        if type(n) is not int or not max(low, total + possible - stats["requests"]) <= n <= min(possible, high):
            return None
    expected = _summary(record, stats, matched, pages)
    if raw.get("version") in (2, 3, 4):
        subset = raw["matched_matrix"]
        if not _valid_subset(subset, matrix, seen, matched, total):
            return None
        expected = _with_matrix(expected, matrix, subset)
        if raw["version"] in (3, 4):
            expected = sample_proof.validate(record, stats, ledger, expected, raw["proof"])
    # Exact shape and scalar types. Never import prose or extra fields from a companion file.
    return expected if digest(expected) == digest(raw) else None


def restore(directory, record):
    """Read only the local summary for this response. No path from the record is used."""
    folder = Path(directory) / digest(record)
    source = folder / "sample.json"
    try:
        collision = folder.with_name(folder.name + ".ambiguous")
        if collision.exists() or collision.is_symlink():
            return _missing(record, "ambiguous")
        if folder.is_symlink() or source.is_symlink():
            return _missing(record, "invalid")
        if not source.is_file():
            return _missing(record, "missing")
        if source.stat().st_size <= 1_000_000:
            view = _check_saved(record, read_response(source))
            if view:
                return {**view, "saved": True}
    except (OSError, KeyError, ValueError, TypeError, RecursionError, OverflowError, IndexError):
        pass
    return _missing(record, "invalid")
