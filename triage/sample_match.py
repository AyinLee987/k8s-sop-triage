"""Join one final frontend poll to visible Holmes log pages, in memory only."""

from __future__ import annotations

import hashlib
import json
import secrets
import tempfile
from collections import Counter
from pathlib import Path

from triage import remediate, symptom_scope
from triage.frontend_failures import visible_log_pages
from triage.request_sample import completions
from triage.reviewer import digest
from triage.trajectory import observation_events


class Sample:
    """Opaque single-investigation index. No persistent or cross-run request identifiers."""

    __slots__ = ("_key", "_rows", "_stats")

    def __init__(self, stats, rows, body):
        self._stats = digest(stats)
        self._key = secrets.token_bytes(32)
        self._rows = {}
        # The monitor deduplicates by path, session, status and elapsed time.
        # Repeated rows can still disagree on the method or exact end time.
        parsed = {}
        for req, item in completions(body):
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


def _measurement(record, sample):
    stats = record.get("observed", record.get("before"))
    if not isinstance(sample, Sample) or not isinstance(stats, dict) or not sample.matches(stats):
        return None
    marker = symptom_scope.MARKER
    lines = [s[len(marker) :] for s in symptom_scope._user_lines(record) if s.startswith(marker)]
    if len(lines) != 1 or lines[0] not in {remediate.describe(stats, checkout=mode) for mode in (True, False)}:
        return None
    return stats


def _collect(record, events):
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
        for req, item in completions(body):
            if req not in seen:
                seen[req] = (event["target"], item, call if item else None)
                continue
            target, previous, first = seen[req]
            if (target, previous) != (event["target"], item):
                seen[req] = (target, None, first or (call if item else None))
    return seen, pages


def inspect(record, sample):
    """Retrospective per-call overlap. Never identify individual logged users."""
    stats = _measurement(record, sample)
    if not stats or (events := observation_events(record)) is None:
        return None
    seen, pages = _collect(record, events)
    if not pages:
        return None
    matched = Counter()
    for req, (_, item, first) in seen.items():
        if first is None:
            continue
        status = sample.classify(req, item, stats["requests"]) if item else "unknown"
        pages[first][status] += 1
        if status == "matched":
            matched["orders"] += item.path == remediate.CHECKOUT
            matched["slow"] += item.ms >= 180
            matched["http_5xx"] += item.status >= 500
    totals = {k: sum(p[k] for p in pages.values()) for k in ("matched", "absent", "changed", "unknown")}
    return {
        "version": 1,
        "record_digest": digest(record),
        "requests": stats["requests"],
        "unconfirmed": stats["requests"] - totals["matched"],
        **totals,
        "coverage": {
            key: {"matched": matched[key], "total": stats[field]}
            for key, field in (
                ("orders", "checkout_attempts"),
                ("slow", "slow_180ms"),
                ("http_5xx", "http_500"),
            )
        },
        "pages": list(pages.values()),
    }


def markdown(view):
    lines = [
        "## 监控样本与可见日志逐笔核对",
        "",
        (
            f"生成摘要的 {view['requests']} 笔请求中，能与工具日志逐笔匹配 {view['matched']} 笔，"
            f"还有 {view['unconfirmed']} 笔未能确认。"
        ),
        "",
    ]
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


def publish(directory, record, sample):
    """Write a local pair of aggregate files, named by the complete original response."""
    if not (view := inspect(record, sample)):
        raise ValueError("sample comparison unavailable")
    root = Path(directory)
    root.mkdir(parents=True, exist_ok=True)
    dest = root / view["record_digest"]
    with tempfile.TemporaryDirectory(dir=root, prefix=".sample-") as tmp:
        stage = Path(tmp) / "ready"
        stage.mkdir()
        (stage / "sample.json").write_text(json.dumps(view, indent=2) + "\n", encoding="utf8", newline="\n")
        (stage / "sample.md").write_text(markdown(view), encoding="utf8", newline="\n")
        if dest.exists() or dest.is_symlink():
            raise FileExistsError("sample report already exists")
        stage.rename(dest)
    return dest
