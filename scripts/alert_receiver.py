"""Receive Alertmanager webhooks and start one HolmesGPT investigation per incident (docs/ALERTING.md section 8).

  python scripts/alert_receiver.py --cluster sop-lab-3 --holmes-url http://alert-triage-holmes-sop-lab-3:5050 --out /out

Runs in the alert-triage-<cluster> container (scripts/Start-AlertTriage.ps1). Alertmanager posts every notification of
the route "holmes-triage" (monitoring/kps-values.yaml: the Online Boutique user-side alerts) to POST /alertmanager.

  1. Only firing Boutique* alerts of namespace boutique count.
  2. One incident, one investigation (docs/INCIDENTS_AND_AGENTS.md section 1). An alert is known by its fingerprint
     and start time. The first alert not seen before opens an incident and starts its investigation (if fewer than
     --daily-cap ran today, UTC). The incident stays open while any of its alerts is firing, and until --quiet seconds
     after the last of them resolved (Alertmanager's endsAt). A new alert while it is open - including the same alert
     firing again after a short gap - is attached to it and starts nothing; so is any alert while an investigation
     runs. Ignore replays of resolved keys and keys assigned to older incidents. Each remaining notification carries
     the whole state of its Alertmanager group, so an alert no longer in it as firing counts as resolved.
  3. The investigation: sample frontend logs starting 150 s before collection, including the wait for orders
     (triage.remediate.observe, as the fourth bank measures it before its question); the fourth bank's prompt with
     the alerts in place of the user's complaint; POST to HolmesGPT's /api/chat with holmes/prompts/system-v3.md as
     additional_system_prompt.
  4. Records: <out>/<time>-<alerts>/incident.json (everything, including the agent's tool calls) and report.md (for
     people); one line per event in <out>/events.jsonl. The state (alerts seen, the open incident and which of its
     alerts fire, today's count) is rebuilt from events.jsonl on start, so a restart does not investigate the same
     alert twice.

GET /healthz answers ok; GET /status shows the running investigation and the counters; GET /events?since=<UTC time>
returns the events from then on (scripts/alert_batch.py reads them).

--record-only (alert coverage, docs/ALERTING.md section 9): everything above except calling the agent. The incident
record holds the alerts, what users saw and the prompt the agent would have been given; no model is called.
"""
from __future__ import annotations

import argparse
import json
import os
import re
import sys
import tempfile
import threading
import time
import urllib.error
import urllib.request
import uuid
from datetime import UTC, datetime
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Callable
from urllib.parse import parse_qs, urlparse

REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO))
sys.path.insert(0, str(REPO / "scripts"))

from triage import boutique, holmes_io, remediate, traffic_scope  # noqa: E402
from triage.kube import KubectlRunner  # noqa: E402

NS = "boutique"
OBSERVE_SECONDS = 150
MAX_WEBHOOK_BYTES = 1 << 20
# Blended DeepSeek price of the fourth bank's runs (DeepSeek console, 2026-11-25): 23.37M tokens ~ 4.9 yuan,
# 37.41M ~ 7.9 yuan. An estimate for the report; the console is the reference.
CNY_PER_M_TOKENS = 0.21
TOKEN_FIELDS = ("prompt_tokens", "completion_tokens", "cached_tokens", "total_tokens")
# The optional request sample is opaque to the receiver and lives only in this investigation.
Observation = dict | tuple[dict, object | None]


def utc(ts: float) -> str:
    return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(ts))


def boutique_alerts(payload: dict) -> list[dict]:
    """The notification's Boutique* alerts of namespace boutique, firing or resolved."""
    out = []
    for a in payload.get("alerts") or []:
        labels = a.get("labels") or {}
        if str(labels.get("alertname", "")).startswith("Boutique") and labels.get("namespace") == NS:
            out.append(a)
    return out


def firing_boutique_alerts(payload: dict) -> list[dict]:
    return [a for a in boutique_alerts(payload) if a.get("status") == "firing"]


def alert_key(a: dict) -> str:
    ident = a.get("fingerprint") or json.dumps(a.get("labels") or {}, sort_keys=True)
    return f"{ident}@{a.get('startsAt', '')}"


def alert_names(alerts: list[dict]) -> list[str]:
    return sorted({(a.get("labels") or {}).get("alertname", "?") for a in alerts})


# Only local rule names may enter the report's follow-up note. A notification
# can also contain old firing alerts, so its sorted names cannot be zipped to keys.
_RULES = {
    "BoutiqueSlowRequests": "慢请求增多",
    "BoutiqueCheckoutSlow": "下单慢",
    "BoutiqueServerErrors": "服务端错误增多",
}


def _attached_rules(alerts: list[dict], keys: list[str]) -> set[str]:
    admitted = set(keys)
    names: dict[str, set[str]] = {}
    for alert in alerts:
        key = alert_key(alert)
        if key in admitted:
            names.setdefault(key, set()).add(alert["labels"]["alertname"])
    return {name for group in names.values() if len(group) == 1 for name in group if name in _RULES}


def parse_ts(value: str | None) -> float | None:
    """Alertmanager / event times (2026-12-09T01:52:18.298Z) -> epoch seconds; None for empty or the zero time."""
    if not isinstance(value, str) or len(value) < 19 or value.startswith("0001-"):
        return None
    try:
        stamp = datetime.fromisoformat(value)
        return stamp.replace(tzinfo=stamp.tzinfo or UTC).timestamp()
    except (ValueError, OverflowError, OSError):
        return None


class Gate:
    """Decides which notifications start an investigation (rule 2 above). Thread-safe."""

    def __init__(self, quiet_s: float, daily_cap: int, clock: Callable[[], float] = time.time):
        self.quiet_s = quiet_s
        self.daily_cap = daily_cap
        self.clock = clock
        self.lock = threading.RLock()  # Receiver journals offer/finish while holding the same lock.
        self.seen: dict[str, str] = {}      # alert key -> incident it belongs to
        self.resolved_keys: set[str] = set()  # explicit resolutions only, including those received before a firing
        self.incident: str | None = None    # the latest incident (open or closed, see _open)
        self.firing: set[str] = set()       # keys of the incident's alerts that are firing
        self.last_resolved: float | None = None
        self.running: str | None = None
        self.reserved_at: float | None = None
        self.last_incident: str | None = None
        self.last_end: float | None = None
        self.day = ""
        self.today = 0

    def _count_day(self, now: float) -> None:
        day = time.strftime("%Y-%m-%d", time.gmtime(now))
        if day > self.day:  # a clock rollback must not grant a second budget for a past day
            self.day, self.today = day, 0

    def _open(self, now: float) -> bool:
        if self.incident is None:
            return False
        if self.running or self.firing:
            return True
        return self.last_resolved is not None and now - self.last_resolved < self.quiet_s

    def _prior_incident(self, key: str) -> bool:
        """An episode missing from an older group may never have received an explicit end."""
        return key in self.seen and self.seen[key] != self.incident

    def _track(self, firing: list[dict], resolved: list[dict], now: float) -> None:
        """Which of the incident's alerts fire, from a notification that carries the group's whole state."""
        if self.incident is None:
            return
        now_firing = {alert_key(a) for a in firing if self.seen.get(alert_key(a)) == self.incident}
        gone = self.firing - now_firing
        if gone:
            ends = {}
            for a in resolved:
                end = parse_ts(a.get("endsAt"))
                start = parse_ts(a.get("startsAt"))
                if end is not None and end <= now and not (start is not None and end < start <= now):
                    ends[alert_key(a)] = end
            # an alert missing from the notification without an end time has resolved by now at the latest
            times = [ends.get(k, now) for k in gone] + ([self.last_resolved] if self.last_resolved is not None else [])
            self.last_resolved = max(times)
        self.firing = now_firing

    def _continues(self, fresh: list[dict], now: float, had_firing: bool) -> bool:
        """A delayed group can bridge the quiet period or report both sides of a long gap."""
        if self._open(now):
            return True
        if self.last_resolved is None:
            return False
        for a in fresh:
            start = parse_ts(a.get("startsAt"))
            if start is None or not self.last_resolved <= start <= now:
                # No reliable gap. Keep a mixed transition together. For separate
                # notifications use the state at delivery (already closed here).
                if had_firing:
                    return True
            elif start - self.last_resolved < self.quiet_s:
                return True
        return False

    def offer(self, alerts: list[dict], resolved: list[dict] | None = None, *,
              reserve: Callable[[str], None] | None = None) -> tuple[str, str, list[str]]:
        """alerts: the notification's firing Boutique alerts; resolved: its resolved ones.
        A failed directory reservation returns unavailable without consuming new keys or budget.
        Other decisions are ("start", incident id, keys) or ("skip", reason, attached keys)."""
        with self.lock:
            now = self.clock()
            self._count_day(now)
            # A replay is not a current group snapshot. Passing an empty group to _track would
            # retire unrelated live alerts. A new startsAt, even on the same fingerprint, is fresh.
            alerts = [a for a in alerts if alert_key(a) not in self.resolved_keys]
            resolved = [a for a in resolved or [] if alert_key(a) not in self.resolved_keys]
            ended = {alert_key(a) for a in resolved}
            if any(alert_key(a) in ended for a in alerts):
                raise ValueError("conflicting states for one alert key")
            self.resolved_keys.update(ended)
            # A first late resolution is worth remembering. A delivery containing
            # only previous incidents cannot establish that a current key is gone.
            alerts = [a for a in alerts if not self._prior_incident(alert_key(a))]
            resolved = [a for a in resolved if not self._prior_incident(alert_key(a))]
            if not alerts and not resolved:
                return "skip", "no current Boutique alert", []
            # Apply recoveries before assigning fresh keys. A denied start must also
            # retain the recoveries in the journal, but must not consume a new key.
            had_firing = bool(self.firing)
            self._track(alerts, resolved, now)
            fresh = [a for a in alerts if alert_key(a) not in self.seen]
            new = [alert_key(a) for a in fresh]
            if new and not self._continues(fresh, now, had_firing):
                if utc(now)[:10] < self.day:
                    return "skip", "clock moved to an earlier UTC day", []
                if self.today >= self.daily_cap:
                    return "skip", f"daily cap reached ({self.today} investigations today)", []
                slug = re.sub(r"[^a-zA-Z0-9_+-]", "_", "+".join(alert_names(fresh)))[:96]
                base = time.strftime("%Y%m%d-%H%M%S", time.gmtime(now)) + "-" + slug
                incident = base
                suffix = 1
                # The journal need not contain every older folder. Reserve on the filesystem
                # before logging a start or admitting a paid investigation.
                taken = set(self.seen.values())
                while True:
                    if incident not in taken:
                        try:
                            if reserve is not None:
                                reserve(incident)
                            break
                        except FileExistsError:
                            pass
                        except OSError:
                            return "unavailable", "incident directory unavailable", []
                    suffix += 1
                    incident = f"{base}-{suffix}"
                self.seen.update(dict.fromkeys(new, incident))
                self.incident, self.firing, self.last_resolved = incident, set(new), None
                self.running = incident
                self.reserved_at = now
                self.today += 1
                return "start", incident, new
            if new:
                self.seen.update(dict.fromkeys(new, self.incident))
                self.firing.update(new)
            if not alerts:
                return "skip", "no firing Boutique alert", []
            if new:
                state = "investigation running" if self.running else "open"
                return "skip", f"attached to the open incident {self.incident} ({state})", new
            return "skip", f"already handled ({self.seen[alert_key(alerts[0])]})", []

    def finish(self, incident: str) -> None:
        with self.lock:
            if self.running == incident:
                self.running = None
            self.last_incident, self.last_end = incident, self.clock()

    def restore(self, events: list[dict]) -> None:
        """Rebuild the state from a previous run's events.jsonl. An investigation that was running when the receiver
        stopped counts as ended then (its alerts are not investigated again)."""
        with self.lock:
            for ev in events:
                kind, inc, t = ev.get("event"), ev.get("incident"), parse_ts(ev.get("time"))
                keys = ev.get("keys", [])
                if not isinstance(keys, list) or any(not isinstance(k, str) for k in keys):
                    raise ValueError("invalid alert keys in events.jsonl")
                if kind == "start" and (not isinstance(inc, str) or not inc or not keys or t is None):
                    raise ValueError("invalid start in events.jsonl, cannot safely restore the daily cap")
                if kind == "resolved":
                    # Older receivers recorded a group snapshot even for a replay of a past
                    # incident's resolution. Any accompanying firing already has a start/skip row.
                    replay = keys and all(k in self.resolved_keys or self._prior_incident(k) for k in keys)
                    self.resolved_keys.update(keys)
                    if replay:
                        continue
                if kind in ("start", "skip"):
                    ended = ev.get("resolved_keys", [])
                    if not isinstance(ended, list) or any(not isinstance(k, str) for k in ended):
                        raise ValueError("invalid resolved keys in events.jsonl")
                    self.resolved_keys.update(ended)
                    for k in ev.get("keys") or []:
                        self.seen[k] = inc or self.incident or "?"
                if kind == "start" and t is not None:
                    self._count_day(t)
                    self.today += 1
                    self.incident, self.last_resolved, self.firing = inc, None, set()
                    self.last_incident, self.last_end = inc, t
                if kind == "finish" and t is not None:
                    self.last_incident, self.last_end = inc, t
                if "firing" in ev and self.incident is not None:
                    before = self.firing
                    self.firing = {k for k in ev["firing"]
                                   if self.seen.get(k) == self.incident and k not in self.resolved_keys}
                    if "last_resolved" in ev:
                        self.last_resolved = ev["last_resolved"]
                    elif before - self.firing:
                        ends = [parse_ts(e) for e in ev.get("ended") or []]
                        self.last_resolved = max(self.last_resolved or 0.0,
                                                 max([e for e in ends if e is not None] or [t or 0.0]))

    def status(self) -> dict:
        with self.lock:
            now = self.clock()
            self._count_day(now)
            is_open = self._open(now)
            closes = (utc(self.last_resolved + self.quiet_s)
                      if is_open and not self.running and not self.firing and self.last_resolved else None)
            return {"running": self.running, "incident": self.incident if is_open else None,
                    "incident_firing": len(self.firing) if is_open else 0, "closes_at": closes,
                    "last_incident": self.last_incident, "last_end": utc(self.last_end) if self.last_end else None,
                    "today": self.today, "daily_cap": self.daily_cap, "quiet_s": self.quiet_s, "alerts_seen": len(self.seen)}


def describe_alerts(alerts: list[dict]) -> str:
    lines = []
    for a in sorted(alerts, key=lambda x: x.get("startsAt", "")):
        labels, ann = a.get("labels") or {}, a.get("annotations") or {}
        start = (a.get("startsAt") or "")[:19].replace("T", " ")
        summary = ann.get("summary", "").rstrip("。")
        lines.append(f"- {labels.get('alertname', '?')}（{start} UTC 开始）：{summary}。{ann.get('description', '')}".rstrip())
    return "\n".join(lines)


def build_prompt(alerts: list[dict], obs: dict, ns: str = NS) -> str:
    """The fourth bank's prompt (scripts/holmes_pilot.py build_prompt, version v4), with the alerts in place of the
    user's complaint."""
    from holmes_pilot import CHECK_STEPS, FORMAT_V4, PROD_FRAME_V3

    return (PROD_FRAME_V3 + f"命名空间 {ns} 里出了问题。告警系统报告：\n{describe_alerts(alerts)}\n"
            f"监控看到的用户侧情况：{remediate.describe(obs, checkout=True)}\n\n"
            f"请排查根因。你只有只读权限；这次只需要定位原因，不需要提出或执行修复。\n\n{CHECK_STEPS}\n\n{FORMAT_V4}")


# Only final-block status may supply this local detail. No upstream exception
# text, report fields, candidate repairs or payload fragments enter the hint.
_REJECTIONS = {
    "malformed": "最终诊断结构无法解析。请核对输出格式，尤其是最后一个 JSON 块是否完整。",
    "nonfinal": "诊断块之后仍有内容。请确认哪个版本是最终答复。",
    "reported_error": "诊断对象的错误或退出状态字段未通过检查。请核对本次调查是否成功完成。",
    "incomplete_answer": "诊断对象的结束状态不完整。请核对生成过程是否正常结束。",
}


def parse_answer(text: str, *, strict: bool = False) -> dict | None:
    """Legacy prose has no structured conclusion. Never reuse an earlier draft."""
    answer, status = holmes_io.diagnosis_block(text)
    if strict and status not in ("complete", "unstructured"):
        raise _BadResponse("invalid final diagnosis", rejection=status)
    return answer


def usage(resp: dict) -> dict:
    """Read independent numeric fields even if the investigation failed. Never forward a provider mapping."""
    meta = resp.get("metadata")
    costs = meta.get("costs") if isinstance(meta, dict) else None
    if not isinstance(costs, dict):
        return {}
    # Bound counters before converting to a cost estimate or logging them as integers.
    out = {k: v for k, v in holmes_io.usage(costs).items() if k in TOKEN_FIELDS}
    cost = costs.get("total_cost")
    if type(cost) in (int, float) and 0 <= cost < 2**63:
        out["total_cost"] = cost
    if out.get("total_tokens"):
        out["cny_estimate"] = round(out["total_tokens"] / 1e6 * CNY_PER_M_TOKENS, 3)
    return out


def _observation_text(rec: dict) -> str:
    """The initial lookback and investigation runtime are not the measurement duration."""
    # Pilot records call the pre-investigation observation "before". Never mix two samples.
    obs = rec.get("observed", rec.get("before"))
    if not isinstance(obs, dict) or not obs:
        return "未取得用户侧观测。"
    if not obs.get("observation_error"):
        seconds = obs.get("seconds")
        minimum = 0 if obs.get("summary_revision") == traffic_scope.SUMMARY_REVISION else 1
        if type(seconds) not in (int, float) or not minimum <= seconds < 2**63:
            return "监控计时时长缺失或无效，无法核对用户侧情况。"
        if minimum == 0 and not remediate.consistent_observation(obs):
            return "监控观测不完整，无法核对用户侧情况。"
        if type(obs.get("requests")) is not int or obs["requests"] < 0:
            return "监控观测不完整，无法核对用户侧情况。"
    try:
        return remediate.describe(obs, checkout=True)
    except (KeyError, TypeError, ValueError, OverflowError):
        return "监控观测不完整，无法核对用户侧情况。"


def render_report(rec: dict, *, receipt: str | None = None, attached: tuple[str, ...] = ()) -> str:
    lines = [f"# 告警排障 {rec['incident']}", "",
             f"- 集群：{rec['cluster']}，命名空间 {rec['namespace']}",
             "- 告警：", *("  " + line for line in describe_alerts(rec["alerts"]).splitlines())]
    if receipt is not None and re.fullmatch(r"review-[0-9a-f]{32}\.md", receipt):
        lines[2:2] = [f"已请求离线复核。[查看本次回执]({receipt})。若回执尚未生成，复核状态未确认。", ""]
    lines.append(f"- **排查前的用户侧情况**　{_observation_text(rec)}")
    u = rec.get("usage") or {}
    spent = (f"，token {u['total_tokens']:,}（约 {u['cny_estimate']} 元）" if u.get("total_tokens") else "")
    if rec.get("record_only"):
        lines.append(f"- 只记录模式：{rec.get('started_at')} 本该开始排查，没有调用 Agent（下面没有结论）")
    else:
        records = rec.get("tool_calls")
        if isinstance(records, list) and (records or rec.get("tool_calls_provided") is True):
            detail = f"独立工具清单有 {len(records)} 条记录"
        elif rec.get("tool_calls_provided") is False:
            detail = "未提供独立工具清单，调用次数未知"
        else:
            # Rejected diagnoses omit tool records. Old incidents also
            # normalized both a missing list and an explicit empty list to [].
            detail = "工具调用次数未知"
        lines.append(f"- 排查：{rec.get('started_at')} 开始，用时 {rec.get('seconds', '?')} 秒，{detail}{spent}")
    if attached and rec.get("answer") and not rec.get("error") and not rec.get("record_only"):
        new = sorted(set(_RULES).intersection(attached).difference(alert_names(rec["alerts"])))
        if new:
            kinds = "、".join(f"{_RULES[name]}（{name}）" for name in new)
            lines += [
                "",
                "## 接收器补充的告警",
                "",
                f"本次调查另收到{kinds}。这些类型未列入发给 Holmes 的首批告警清单。",
                "请核对下方结论是否解释了这些症状。原有监控或工具结果也可能提到它们，告警当前状态需另查。",
            ]
    if rec.get("error"):
        lines += ["", "## 出错", "", f"```\n{rec['error']}\n```"]
        reason = rec.get("diagnosis_rejection")
        if isinstance(reason, str) and reason in _REJECTIONS:
            lines += ["", "本次未发布根因。" + _REJECTIONS[reason]]
    ans = rec.get("answer")
    if ans:
        lines += ["", "## 结论", "", "| 角色 | 对象 | 机制 | 原因 | 把握 |", "| --- | --- | --- | --- | --- |"]
        for rc in ans.get("root_causes") or []:
            cells = [rc.get("role", ""), rc.get("object", ""), rc.get("mechanism", ""), rc.get("cause", ""), rc.get("confidence", "")]
            lines.append("| " + " | ".join(str(c).replace("|", "/").replace("\n", " ") for c in cells) + " |")
        if ans.get("unexplained"):
            lines += ["", "未解释的症状：", *(f"- {x}" for x in ans["unexplained"])]
        if ans.get("explanation"):
            lines += ["", f"一句话：{ans['explanation']}"]
    elif rec.get("analysis"):
        lines += ["", "回答里没有能解析的 JSON 结论，见下面的完整回答。"]
    if rec.get("analysis"):
        lines += ["", "## Agent 的完整回答", "", rec["analysis"]]
    return "\n".join(lines) + "\n"


def _write_file(path: Path, content: str) -> None:
    """Publish one complete file. A failed write never presents a truncated JSON as a valid trace."""
    tmp = tempfile.NamedTemporaryFile(mode="w", encoding="utf-8", errors="backslashreplace",
                                       dir=path.parent, delete=False)
    partial = Path(tmp.name)
    try:
        with tmp as out:
            out.write(content)
            out.flush()
            os.fsync(out.fileno())
        os.replace(partial, path)
    finally:
        partial.unlink(missing_ok=True)


def _restore_events(path: Path) -> list[dict]:
    """Only a torn final append can be repaired. A corrupt complete row may hide a charged start."""
    if not path.exists():
        return []
    rows = []
    with path.open("rb+") as source:
        while raw := source.readline():
            if not raw.strip() and raw.endswith(b"\n"):
                continue
            try:
                event = json.loads(raw.decode("utf-8"))
            except (UnicodeDecodeError, json.JSONDecodeError) as exc:
                if raw.endswith(b"\n"):
                    raise ValueError("invalid complete row in events.jsonl, refusing to reset the daily cap") from exc
                # The worker never launches before start + newline is durable. Preserve the tail for inspection.
                with tempfile.NamedTemporaryFile(dir=path.parent, prefix="events.torn-", delete=False) as backup:
                    backup.write(raw)
                source.truncate(source.tell() - len(raw))
                source.flush()
                os.fsync(source.fileno())
                break
            if not isinstance(event, dict) or not isinstance(event.get("event"), str):
                raise ValueError("invalid event in events.jsonl")
            rows.append(event)
            if not raw.endswith(b"\n"):
                source.write(b"\n")  # valid final JSON, missing just the line terminator
                source.flush()
                os.fsync(source.fileno())
    return rows


def _review_error(step: str, exc: Exception) -> None:
    try:
        print(f"offline {step} failed ({type(exc).__name__})", file=sys.stderr)
    except (OSError, ValueError):
        pass


def _failure(exc: Exception) -> str:
    # Preserve status without copying request data or arbitrary upstream response bodies into /events.
    if isinstance(exc, _BadResponse):
        return f"HolmesGPT: {exc}"
    http = re.search(r"\bHTTP [1-5][0-9]{2}\b", str(exc))
    return type(exc).__name__ + (f": {http[0]}" if http else "")


class _BadResponse(ValueError):
    """Only fixed local descriptions are safe to show in the events feed."""

    def __init__(self, message: str, *, rejection: str | None = None):
        super().__init__(message)
        self.rejection = rejection if rejection in _REJECTIONS else None


def _diagnosis(resp: dict, counters: dict) -> dict:
    """Stage the entire result before publishing a conclusion or enabling local review."""
    meta = resp.get("metadata")
    if meta is not None and not isinstance(meta, dict):
        raise _BadResponse("malformed token metadata")
    costs = (meta or {}).get("costs")
    if costs is not None and (
        not isinstance(costs, dict)
        or any(costs.get(k) is not None and k not in counters for k in (*TOKEN_FIELDS, "total_cost"))
    ):
        raise _BadResponse("malformed token metadata")
    text = resp.get("analysis")
    if issue := holmes_io.terminal_problem(resp, text, chat=True):
        raise _BadResponse(issue)
    calls = resp.get("tool_calls")
    if calls is not None and (not isinstance(calls, list) or any(not isinstance(c, dict) for c in calls)):
        raise _BadResponse("malformed tool_calls")
    answer = parse_answer(text, strict=True)
    if answer is not None:
        causes = answer.get("root_causes")
        if not isinstance(causes, list):
            raise _BadResponse("malformed root_causes")
        for cause in causes:
            if not isinstance(cause, dict) or any(
                not isinstance(cause.get(k), str) or not cause[k].strip() for k in ("object", "cause")
            ):
                raise _BadResponse("malformed root_causes")
            if any(not isinstance(cause.get(k, ""), str) for k in ("role", "mechanism", "confidence")):
                raise _BadResponse("malformed root_causes")
        if not isinstance(answer.get("unexplained", []), list):
            raise _BadResponse("malformed unexplained")
    fields = {"analysis": text, "answer": answer, "tool_calls": calls or [], "metadata": meta,
              "tool_calls_provided": calls is not None,
              "conversation_history": holmes_io.history(resp, chat=True)}
    # An absent counter is optional. A bad declaration must not turn into
    # absence during publication, or a partial transcript could look complete.
    for key in ("num_llm_calls", "num_compactions"):
        if key in resp:
            fields[key] = resp[key] if holmes_io.valid_counter(resp[key]) else None
    if "prompt_version" in resp:
        version = resp["prompt_version"]
        fields["prompt_version"] = version if version in ("v1", "v2", "v3", "v4") else None
    # Do not import CLI results or experimental feedback as ordinary chat evidence.
    from triage import grading_feedback

    if "result" in resp or any(grading_feedback.FIELDS.intersection(part) for part in (resp, meta or {})):
        fields["unverified_chat_history"] = True
    # Escaped lone surrogates and overflowing numbers must not produce invalid incident files.
    json.dumps(fields, ensure_ascii=False, allow_nan=False).encode("utf-8")
    return fields


def _validate_payload(payload: dict) -> None:
    if not isinstance(payload, dict) or not isinstance(payload.get("alerts"), list):
        raise ValueError("missing alerts")
    for alert in payload["alerts"]:
        if not isinstance(alert, dict):
            raise ValueError("invalid alert")
        for field in ("labels", "annotations"):
            mapping = alert.get(field, {})
            if not isinstance(mapping, dict) or any(not isinstance(v, str) for v in mapping.values()):
                raise ValueError("invalid alert labels or annotations")
        if alert.get("status") not in ("firing", "resolved") or parse_ts(alert.get("startsAt")) is None:
            raise ValueError("invalid alert status or start time")
        if any(not isinstance(alert.get(name, ""), str) for name in ("endsAt", "fingerprint")):
            raise ValueError("invalid alert metadata")


class Receiver:
    """chat=None: record-only mode (no agent is called)."""

    def __init__(self, cluster: str, out: Path, gate: Gate, observe: Callable[[str], Observation],
                 chat: Callable[[str, str], dict] | None, system_prompt: str, clock: Callable[[], float] = time.time,
                 *, offline_review: bool = False):
        self.offline_review = offline_review
        self.cluster, self.out, self.gate = cluster, out, gate
        self.observe, self.chat, self.system_prompt, self.clock = observe, chat, system_prompt, clock
        self.out.mkdir(parents=True, exist_ok=True)
        self.events = self.out / "events.jsonl"
        # Only the running investigation, protected by gate.lock. Never reconstructed on restart.
        self._attached: dict[str, set[str]] = {}
        self.write_lock = threading.Lock()
        self.journal_failed = False
        past = _restore_events(self.events)
        self.gate.restore(past)
        last = next((e for e in reversed(past) if e["event"] in {"start", "finish", "interrupted"}), None)
        if last and last["event"] == "start":
            self.log("interrupted", incident=last["incident"], keys=[], error="no durable finish before restart")

    def events_since(self, since: str = "") -> list[dict]:
        if not self.events.exists():
            return []
        with self.write_lock:
            lines = self.events.read_text(encoding="utf-8").split("\n")
        return [e for e in (json.loads(x) for x in lines if x.strip()) if e.get("time", "") >= since]

    def log(self, event: str, **fields) -> None:
        rec = {"time": utc(self.clock()), "event": event, **fields}
        encoded = json.dumps(rec)
        with self.write_lock:
            if self.journal_failed:
                raise OSError("receiver journal unavailable")
            try:
                with self.events.open("a", encoding="utf-8") as f:
                    f.write(encoded + "\n")
                    f.flush()
                    os.fsync(f.fileno())
            except OSError:
                self.journal_failed = True  # an uncertain append must not be followed by another start
                raise
        try:
            print(encoded, flush=True)
        except (OSError, ValueError):
            pass  # stdout is not part of the journal

    def _reserve(self, incident: str) -> None:
        (self.out / incident).mkdir(mode=0o700, exist_ok=False)

    def handle(self, payload: dict, inline: bool = False) -> tuple[str, str]:
        _validate_payload(payload)
        resolved = [a for a in boutique_alerts(payload) if a.get("status") == "resolved"]
        alerts = firing_boutique_alerts(payload)
        if not alerts and not resolved:
            return "skip", "no firing Boutique alert"
        # A competing webhook must never journal its snapshot before the decision it depends on.
        # Do not hold this lock during observation or a model call.
        with self.gate.lock:
            if self.journal_failed:
                raise OSError("receiver journal unavailable")
            decision, info, keys = self.gate.offer(alerts, resolved, reserve=self._reserve)
            state = {"firing": sorted(self.gate.firing), "last_resolved": self.gate.last_resolved}
            # A crash can leave only the first row of a mixed notification. Persist the ended
            # identities next to its firing snapshot before emitting the human-readable detail.
            if alerts and resolved:
                state["resolved_keys"] = [alert_key(a) for a in resolved]
            try:
                if decision == "start":
                    # Use the gate's admitted keys for both the journal and the worker prompt.
                    admitted = set(keys)
                    alerts = [a for a in alerts if alert_key(a) in admitted]
                    self.log("start", time=utc(self.gate.reserved_at), incident=info, alerts=alert_names(alerts),
                             keys=keys, **state)
                elif alerts:
                    self.log("skip", reason=info, alerts=alert_names(alerts), keys=keys,
                             incident=self.gate.incident, **state)
                    running = self.gate.running
                    if decision == "skip" and keys and running == self.gate.incident and running in self._attached:
                        self._attached[running].update(_attached_rules(alerts, keys))
                if resolved:
                    state.pop("resolved_keys", None)
                    self.log("resolved", alerts=alert_names(resolved), keys=[alert_key(a) for a in resolved],
                             ended=[a.get("endsAt") for a in resolved], **state)
                if decision == "start" and self.chat is not None:
                    self._attached[info] = set()
            except OSError:
                self.journal_failed = True
                if decision == "start":
                    self.gate.finish(info)
                raise
        if decision == "unavailable":
            # The journal recorded any simultaneous recoveries. A transient directory
            # problem must not disable journal writes or suppress a later retry.
            raise OSError(info)
        if decision == "start":
            if inline:
                self.investigate(info, alerts)
            else:
                try:
                    threading.Thread(target=self.investigate, args=(info, alerts), daemon=True, name=info).start()
                except (RuntimeError, OSError) as exc:
                    self._finish(info, {"error": f"worker: {_failure(exc)}"})
                    raise OSError("worker unavailable") from exc
        return decision, info

    def _finish(self, incident: str, rec: dict) -> None:
        with self.gate.lock:
            try:
                # Keep unrestricted text and provider diagnostics out of the public events stream.
                answer = {} if rec.get("error") else rec.get("answer") or {}
                causes = [
                    f"{c['object']}:{c['mechanism']}" for c in answer.get("root_causes", [])
                    if boutique.event_object(c["object"]) and c.get("mechanism") in boutique.MECHANISMS
                ]
                self.log("finish", incident=incident, keys=[], seconds=rec.get("seconds"), error=rec.get("error"),
                         root_causes=causes, usage=rec.get("usage"), record_only=self.chat is None)
            except OSError:
                self.journal_failed = True
            finally:
                self._attached.pop(incident, None)
                self.gate.finish(incident)

    def investigate(self, incident: str, alerts: list[dict]) -> dict:
        rec: dict = {"incident": incident, "cluster": self.cluster, "namespace": NS,
                     "alerts": [{k: a.get(k) for k in ("labels", "annotations", "startsAt", "fingerprint")} for a in alerts]}
        if self.chat is None:
            rec["record_only"] = True
        started = self.clock()
        sample = None
        receipt = None
        attached = ()
        try:
            measurement = self.observe(utc(started - OBSERVE_SECONDS))
            if isinstance(measurement, tuple):
                measurement, sample = measurement
            if not isinstance(measurement, dict):
                raise TypeError("invalid observation")
            rec["observed"] = measurement
            rec["prompt"] = build_prompt(alerts, rec["observed"])
            rec["started_at"] = utc(self.clock())
            if self.chat is None:
                return rec
            t0 = self.clock()
            resp = self.chat(rec["prompt"], self.system_prompt)
            rec["seconds"] = round(self.clock() - t0)
            # Receiver-side cutoff, independent of wall-clock precision or provider timestamps.
            with self.gate.lock:
                attached = tuple(self._attached.pop(incident, ()))
            if not isinstance(resp, dict):
                raise _BadResponse("missing analysis")
            rec["usage"] = usage(resp)
            rec.update(_diagnosis(resp, rec["usage"]))
        except Exception as exc:   # record and go on: the next incident must still be handled
            rec["error"] = _failure(exc)
            if isinstance(exc, _BadResponse) and exc.rejection:
                rec["diagnosis_rejection"] = exc.rejection
        finally:
            try:
                rec["finished_at"] = utc(self.clock())
                folder = self.out / incident
                # This directory was exclusively created at admission, before the start event.
                _write_file(folder / "incident.json", json.dumps(rec, ensure_ascii=False, indent=1))
                if self.offline_review and not rec.get("error") and not rec.get("record_only"):
                    try:
                        receipt = f"review-{uuid.uuid4().hex}.md"
                    except Exception as exc:
                        _review_error("receipt name", exc)
                _write_file(folder / "report.md", render_report(rec, receipt=receipt, attached=attached))
            except Exception as exc:
                rec["error"] = f"{rec.get('error', '')} artifact: {_failure(exc)}".strip()
            finally:
                self._finish(incident, rec)
        # Offline evidence screening is outside the gate and billing lifecycle.
        # Never invoke the reviewer model from this container or retry the incident.
        if self.offline_review and not rec.get("error") and not rec.get("record_only"):
            try:
                from scripts.trajectory_review import publish_incident

                outcome = publish_incident(folder, sample=sample) if sample is not None else publish_incident(folder)
            except Exception as exc:
                outcome = "failed"
                _review_error("evidence export", exc)
            if receipt is not None:
                try:
                    from triage.incident_receipt import markdown

                    _write_file(folder / receipt, markdown(folder, rec, outcome))
                except Exception as exc:
                    _review_error("receipt export", exc)
            rec["review_status"] = outcome
        return rec


def kubectl_observe(kubeconfig: str, *, match_sample: bool = False) -> Callable[[str], Observation]:
    """triage.remediate.observe over the read-only account: it only reads the frontend's logs."""

    class _Logs:
        k = KubectlRunner(kubeconfig=kubeconfig)

        def _run(self, args, timeout):
            return self.k.run(args, timeout=timeout)

    if match_sample:
        from triage import sample_match

        observe = sample_match.observe
    else:
        observe = remediate.observe
    return lambda since: observe(_Logs(), since, min_seconds=15, max_seconds=90, span_from_since=True)


def holmes_chat(url: str, timeout: float) -> Callable[[str, str], dict]:
    def chat(prompt: str, system_prompt: str) -> dict:
        body = json.dumps({"ask": prompt, "additional_system_prompt": system_prompt, "stream": False}).encode("utf-8")
        req = urllib.request.Request(url.rstrip("/") + "/api/chat", data=body, headers={"Content-Type": "application/json"})
        try:
            with urllib.request.urlopen(req, timeout=timeout) as resp:
                return holmes_io.parse_object(resp.read().decode("utf-8"))
        except urllib.error.HTTPError as exc:
            exc.close()
            raise RuntimeError(f"HolmesGPT answered HTTP {exc.code}") from None
    return chat


def make_handler(receiver: Receiver):
    class Handler(BaseHTTPRequestHandler):
        timeout = 15

        def _send(self, code: int, obj) -> None:
            data = json.dumps(obj).encode("utf-8")
            self.send_response(code)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)

        def do_GET(self):  # noqa: N802
            url = urlparse(self.path)
            if url.path == "/healthz":
                if receiver.journal_failed:
                    self._send(503, {"error": "journal unavailable"})
                else:
                    self._send(200, "ok")
            elif url.path == "/status":
                self._send(200, {"cluster": receiver.cluster, "record_only": receiver.chat is None,
                                 "journal_failed": receiver.journal_failed, **receiver.gate.status()})
            elif url.path == "/events":
                try:
                    events = receiver.events_since((parse_qs(url.query).get("since") or [""])[0])
                except (ValueError, OSError):
                    self._send(503, {"error": "cannot read events"})
                    return
                self._send(200, events)
            else:
                self._send(404, {"error": "not found"})

        def do_POST(self):  # noqa: N802
            if self.path != "/alertmanager":
                self._send(404, {"error": "not found"})
                return
            try:
                size = int(self.headers.get("Content-Length", "0"))
                if size > MAX_WEBHOOK_BYTES:
                    self._send(413, {"error": "webhook too large"})
                    return
                if size <= 0:
                    raise ValueError("missing body")
                body = self.rfile.read(size)
                if len(body) != size:
                    raise ValueError("incomplete body")
                decision, info = receiver.handle(json.loads(body.decode("utf-8")))
            except (ValueError, RecursionError):
                self._send(400, {"error": "invalid Alertmanager payload"})
                return
            except OSError:
                self._send(503, {"error": "receiver unavailable"})
                return
            self._send(200, {"decision": decision, "info": info})

        def log_message(self, fmt, *args):  # the events log is enough
            pass

    return Handler


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--cluster", required=True)
    ap.add_argument("--holmes-url", help="HolmesGPT's HTTP server (not with --record-only)")
    ap.add_argument("--offline-review", action="store_true", help="write local evidence packets without a model call")
    ap.add_argument("--record-only", action="store_true", help="do everything except calling the agent (alert coverage)")
    ap.add_argument("--out", default="/out")
    ap.add_argument("--kubeconfig", default="/creds/diag.kubeconfig", help="the read-only account, for the frontend's logs")
    ap.add_argument("--port", type=int, default=8080)
    ap.add_argument("--quiet", type=float, default=900,
                    help="an incident closes this many seconds after its last alert resolved; until then new alerts join it")
    ap.add_argument("--daily-cap", type=int, default=30, help="most investigations per UTC day (guards against a flapping alert)")
    ap.add_argument("--timeout", type=float, default=1800, help="seconds to wait for HolmesGPT's answer")
    args = ap.parse_args()
    if bool(args.holmes_url) == args.record_only:
        sys.exit("give exactly one of --holmes-url and --record-only")
    if not Path(args.kubeconfig).is_file():
        sys.exit(f"missing {args.kubeconfig} (scripts/Start-AlertTriage.ps1 mints it)")
    system_prompt = (REPO / "holmes" / "prompts" / "system-v3.md").read_text(encoding="utf-8")
    chat = None if args.record_only else holmes_chat(args.holmes_url, args.timeout)
    observe = kubectl_observe(args.kubeconfig, match_sample=args.offline_review and not args.record_only)
    receiver = Receiver(args.cluster, Path(args.out), Gate(args.quiet, args.daily_cap),
                        observe, chat, system_prompt, offline_review=args.offline_review)
    receiver.log("receiver_start", keys=[], holmes=args.holmes_url, record_only=args.record_only,
                 quiet_s=args.quiet, daily_cap=args.daily_cap)
    ThreadingHTTPServer(("0.0.0.0", args.port), make_handler(receiver)).serve_forever()
    return 0


if __name__ == "__main__":
    sys.exit(main())
