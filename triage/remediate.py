"""Fix-and-verify loop for the Online Boutique scenarios: what the agent may change, how the result is observed,
and how the namespace is put back afterwards.

The agent itself stays read-only. At the end of a round it lists the changes it wants in a JSON block; the harness
checks every one against the small set below and runs it with the admin credentials (argument lists, no shell), the
way an engineer approves and executes a proposed fix. Then the harness reports what users see now.
"""
from __future__ import annotations

import json
import math
import re
import time
from collections import Counter
from dataclasses import dataclass
from fractions import Fraction
from statistics import median

from triage import card_refusal, holmes_io, observation_stats, traffic_scope
from triage.boutique import BOUTIQUE_DEPLOYMENTS
from triage.frontend_events import ambiguous_ids, app_source
from triage.holmes_io import parse_object
from triage.kube import resource_present
from triage.log_time import timestamp_ns
from triage.observation_stats import (
    CHECKOUT_P50_LIMIT_MS,
    consistent_observation,
    recovered,
)

NS = "boutique"
TARGETS = [d for d in BOUTIQUE_DEPLOYMENTS if d != "loadgenerator"]   # the load generator is the "users"; leave it alone
ENV_NAME = re.compile(r"^[A-Z_][A-Z0-9_]{0,60}$")
ENV_VALUE = re.compile(r"^[A-Za-z0-9_.:/-]{0,120}$")
APP_LABEL = re.compile(r"^[a-z0-9]([a-z0-9-]{0,40}[a-z0-9])?$")
CPU = re.compile(r"^([1-9][0-9]{1,3}m|[1-4])$")
MAX_ACTIONS = 6

ACTIONS_HELP = """可以申请的修复操作（只有这些；每轮最多 6 个；由运维在 boutique 命名空间执行）：
  {"op": "restart", "deployment": "<名字>"}                                  重建该服务的 Pod
  {"op": "set_env", "deployment": "<名字>", "name": "<变量>", "value": "<值>"}   设置环境变量
  {"op": "unset_env", "deployment": "<名字>", "name": "<变量>"}                 删除环境变量
  {"op": "scale", "deployment": "<名字>", "replicas": <0-3>}                   调整副本数
  {"op": "set_cpu_limit", "deployment": "<名字>", "cpu": "<如 500m 或 1>"}      调整 CPU 上限
  {"op": "set_service_selector", "service": "<名字>", "app": "<标签值>"}        修改 Service 的 selector（app 标签）
  {"op": "set_service_target_port", "service": "<名字>", "port": <端口>}        修改 Service 第一个端口的 targetPort"""


def parse_plan(text: str) -> tuple[dict | None, str]:
    """The last ```json block of the answer (or the last {...} that has an "actions" key)."""
    blocks = re.findall(r"```json\s*(\{.*?\})\s*```", text or "", flags=re.DOTALL)
    candidates = blocks[::-1]
    if not candidates:   # no fence: the last parseable object in the text
        decoder = json.JSONDecoder()
        for start in [m.start() for m in re.finditer(r"\{", text or "")][::-1]:
            try:
                obj, end = decoder.raw_decode(text, start)
            except json.JSONDecodeError:
                continue
            if isinstance(obj, dict) and ("actions" in obj or "root_causes" in obj):
                candidates = [text[start:end]]
                break
    for raw in candidates:
        try:
            plan = json.loads(raw)
        except json.JSONDecodeError:
            continue
        if isinstance(plan, dict) and isinstance(plan.get("actions", []), list):
            return plan, ""
    return None, "no JSON block with root_causes/actions at the end of the answer"


def _container_flag(deployment: str) -> str:
    """The main container in the pinned manifest. Never let kubectl set default to '*' (includes sidecars)."""
    return "--containers=" + {"redis-cart": "redis", "loadgenerator": "main"}.get(deployment, "server")


def to_kubectl(action: dict) -> tuple[list[list[str]], str]:
    """One requested action -> kubectl argument lists, or an error. Nothing outside this function decides what may run."""
    if not isinstance(action, dict):
        return [], "action is not an object"
    op = action.get("op")
    dep, svc = action.get("deployment"), action.get("service")
    if op in ("restart", "set_env", "unset_env", "scale", "set_cpu_limit") and dep not in TARGETS:
        return [], f"unknown deployment {dep!r}"
    if op in ("set_service_selector", "set_service_target_port") and svc not in TARGETS:
        return [], f"unknown service {svc!r}"
    wait = ["-n", NS, "rollout", "status", f"deployment/{dep}", "--timeout=140s"]
    if op == "restart":
        return [["-n", NS, "delete", "pod", "-l", f"app={dep}", "--wait=true", "--timeout=90s"], wait], ""
    if op in ("set_env", "unset_env"):
        name, value = action.get("name"), action.get("value")
        if (not isinstance(name, str) or not ENV_NAME.fullmatch(name)
                or (op == "set_env" and (not isinstance(value, str) or not ENV_VALUE.fullmatch(value)))):
            return [], "environment variable name or value not accepted"
        return [["-n", NS, "set", "env", f"deployment/{dep}", f"{name}={value}" if op == "set_env" else f"{name}-",
                 _container_flag(dep)], wait], ""
    if op == "scale":
        n = action.get("replicas")
        if not isinstance(n, int) or isinstance(n, bool) or not 0 <= n <= 3:
            return [], "replicas must be 0-3"
        return [["-n", NS, "scale", f"deployment/{dep}", f"--replicas={n}"], *([wait] if n else [])], ""
    if op == "set_cpu_limit":
        cpu = str(action.get("cpu", ""))
        if not CPU.fullmatch(cpu) or (cpu.endswith("m") and int(cpu[:-1]) > 4000):
            return [], "cpu must look like 500m or 1 (at most 4)"
        return [["-n", NS, "set", "resources", f"deployment/{dep}", f"--limits=cpu={cpu}", _container_flag(dep)], wait], ""
    if op == "set_service_selector":
        app = action.get("app")
        if not isinstance(app, str) or not APP_LABEL.fullmatch(app):
            return [], "selector value not accepted"
        return [["-n", NS, "patch", "service", svc, "--type=merge", "-p", json.dumps({"spec": {"selector": {"app": app}}})]], ""
    if op == "set_service_target_port":
        port = action.get("port")
        if not isinstance(port, int) or isinstance(port, bool) or not 1 <= port <= 65535:
            return [], "port must be 1-65535"
        return [["-n", NS, "patch", "service", svc, "--type=json", "-p",
                 json.dumps([{"op": "replace", "path": "/spec/ports/0/targetPort", "value": port}])]], ""
    return [], f"unknown op {op!r}"


def plan_problem(plan: dict) -> str:
    """Same non-executing checks at plan intake and when reading a recorded round."""
    if not isinstance(plan.get("actions"), list):
        return "final JSON plan must include an actions list"
    # Check the complete request before the first trial. A successful CLI exit
    # doesn't clear an error in the answer, even on a later action.
    for item in (plan, *plan["actions"]):
        if not isinstance(item, dict):
            continue  # ordinary malformed commands are rejected by to_kubectl
        if holmes_io.envelope_problem(item) or item.get("tool_calls") not in (None, []):
            return "final JSON plan reports an error or incomplete response"
        if item.get("namespace", NS) != NS:
            return "final JSON plan requests a different namespace"
        if item is not plan and "deployment" in item and "service" in item:
            return "ambiguous action target"
    return ""


def action_rejection(position: int, action) -> str:
    """The cap applies to proposal positions, including rejected proposals."""
    if position > MAX_ACTIONS:
        return f"每轮最多 {MAX_ACTIONS} 个操作"
    return to_kubectl(action)[1]


def apply_actions(lc, actions: list) -> list[dict]:
    """Run the accepted actions in order; rejected ones are reported back, not run."""
    results = []
    for action in (actions or [])[:MAX_ACTIONS]:
        cmds, error = to_kubectl(action)
        rec = {"action": action, "accepted": not error}
        if error:
            rec["result"] = f"拒绝：{error}"
        else:
            outs = []
            for args in cmds:
                res = lc._run(args, 150)
                outs.append(("ok" if res.ok else "失败") + ": " + (res.stdout + res.stderr).strip()[-200:])
                if not res.ok:
                    break
            rec["ok"] = all(o.startswith("ok") for o in outs)
            rec["result"] = " | ".join(outs)
        results.append(rec)
    for action in (actions or [])[MAX_ACTIONS:]:
        results.append({"action": action, "accepted": False, "result": f"拒绝：每轮最多 {MAX_ACTIONS} 个操作"})
    return results


# The fourth bank's synthetic monitor and crawler (boutique/ambient-v4.yaml) browse with these fixed sessions. They are not
# users: their requests stay out of the user-side numbers (they still count for the confirm checks).
AMBIENT_SESSIONS = {"00000000-0000-4000-8000-00000000a001", "00000000-0000-4000-8000-00000000a002"}
PROBE_SESSION_PREFIX = "b05e0001-"
CHECKOUT = "/cart/checkout"


@dataclass(frozen=True, repr=False)
class _Request:
    path: str
    status: int
    took_ms: float
    request_id: str
    session: str
    method: str
    end_ns: int | None


def _completed(rec: dict, req_id: str, session: str) -> _Request:
    path, status, duration = rec.get("http.req.path"), rec.get("http.resp.status"), rec.get("http.resp.took_ms")
    if not isinstance(path, str) or not path.startswith("/") or not re.fullmatch(r"[2-5][0-9]{2}", str(status)):
        raise ValueError("invalid completion")
    if type(duration) not in (int, float) and (
        not isinstance(duration, str) or not re.fullmatch(r"[0-9]+(?:\.[0-9]+)?", duration)
    ):
        raise ValueError("missing duration")
    ms = float(duration)
    if not math.isfinite(ms) or ms < 0 or ms >= 2**63:  # frontend logs int64 milliseconds
        raise ValueError("invalid duration")
    method = rec.get("http.req.method", "")
    end = timestamp_ns(rec.get("timestamp"))
    if (not app_source(rec) or not isinstance(rec.get("session", ""), str) or session.strip() != session
            or ("timestamp" in rec and end is None)
            or ("http.req.method" in rec and (
                not isinstance(method, str) or not re.fullmatch("[A-Z]+", method)
                or (path == CHECKOUT and method != "POST")
            ))):
        raise ValueError("invalid request context")
    return _Request(path, int(status), ms, req_id, session, method, end)


def _mentions_completion(line: str) -> bool:
    """A duplicate/escaped message key must not hide a failed request."""
    if "request complete" in line:
        return True
    if "\\u" not in line:
        return False
    try:
        pairs = json.loads(line, object_pairs_hook=tuple)
    except (ValueError, RecursionError):
        return False
    return isinstance(pairs, tuple) and ("message", "request complete") in pairs


def _window(logs: str, *, history: card_refusal.Errors | None = None) -> tuple[list[_Request], int, int, int, int, int]:
    """Rebuild each poll independently. A payment error never credits an unrelated 500."""
    rows: list[_Request] = []
    seen: dict[str, _Request] = {}
    history = history or card_refusal.Errors()
    errors = []
    duplicates = invalid = health = 0
    for line in logs.splitlines():
        try:
            rec = parse_object(line)
        except (ValueError, RecursionError):
            # An invalid error cannot credit a refusal. A damaged completion
            # also blocks recovery for the whole window.
            invalid += _mentions_completion(line)
            if line.lstrip().startswith("{"):
                history.disqualify(ambiguous_ids(line, ("request error",)))
            continue
        session = str(rec.get("session") or "")
        if session in AMBIENT_SESSIONS or session.startswith(PROBE_SESSION_PREFIX):
            continue
        if traffic_scope.is_health(rec.get("http.req.path"), session):
            health += rec.get("message") == "request complete"
            continue
        req_id = rec.get("http.req.id", "")
        if not isinstance(req_id, str) or req_id != req_id.strip():
            invalid += rec.get("message") == "request complete"
            continue
        if rec.get("message") == "request error":
            errors.append((req_id, rec))
        if rec.get("message") != "request complete":
            continue
        try:
            row = _completed(rec, req_id, session)
        except (ValueError, TypeError, OverflowError):
            invalid += 1
            continue
        if req_id:
            if req_id in seen:
                if seen[req_id] == row:
                    duplicates += 1
                else:
                    invalid += 1
                continue
            seen[req_id] = row
        rows.append(row)
    orders = [r for r in rows if r.path == CHECKOUT]
    matches, fallback = history.count(CHECKOUT, errors, orders)
    invalid += sum(history.contradicts(r) for r in rows)
    return rows, matches, fallback, duplicates, invalid, health


def observe(lc, since: str, min_seconds: float = 75, max_seconds: float = 180, sleep=time.sleep, span_from_since: bool = False,
            *, on_sample=None) -> dict:
    """What users see from `since` on: latency of the frontend's requests, HTTP 500s, checkout attempts and failures.
    Waits at least min_seconds, and up to max_seconds for two checkout attempts (the load generator orders rarely).
    By default seconds counts requested polling sleeps. With span_from_since it
    approximates elapsed time from the requested start through the final read.
    Neither measure establishes continuous log coverage across replicas."""
    started = time.time()
    waited = 0.0
    # Repeated --since-time reads describe one growing window. Keep the maximum
    # multiplicity seen, never add polls together. _window already deduplicates
    # identified completions, while identical legacy requests have no IDs.
    prior: Counter[_Request] = Counter()
    prior_invalid = False
    errors = card_refusal.Errors()
    while True:
        res = lc._run(["-n", NS, "logs", "-l", "app=frontend", f"--since-time={since}", "--tail=-1", "--max-log-requests=10"], 30)
        # kubectl may return partial logs on a failed request. Never score the surviving subset.
        rows, card, fallback, duplicates, invalid, health = _window(res.stdout if res.ok else "", history=errors)
        checkouts = [r for r in rows if r.path == CHECKOUT]
        if waited >= min_seconds and (len(checkouts) >= 2 or waited >= max_seconds):
            break
        # With conflicting duplicates, retaining only the first row would make
        # the decision depend on return order, even if the next poll is clean.
        prior_invalid = prior_invalid or bool(invalid)
        prior |= Counter(rows)
        sleep(15)
        waited += 15
    times = sorted(r.took_ms for r in rows)
    def pick(q):
        return round(times[min(len(times) - 1, int(len(times) * q))]) if times else None

    slow = sum(t >= 180 for t in times)
    basis = traffic_scope.POLL_WAIT
    if span_from_since:
        import calendar
        basis = traffic_scope.SINCE if since else traffic_scope.ELAPSED
        waited = round(time.time() - calendar.timegm(time.strptime(since, "%Y-%m-%dT%H:%M:%SZ"))) if since else round(time.time() - started)
    order_p50 = median(r.took_ms for r in checkouts) if checkouts else None
    succeeded = sum(200 <= r.status < 300 for r in checkouts)
    out = {"since": since, "seconds": waited, "requests": len(rows), "slow_180ms": slow,
           "share_slow": round(slow / len(rows), 3) if rows else None, "p50_ms": pick(0.5), "p90_ms": pick(0.9), "p99_ms": pick(0.99),
           "http_500": sum(r.status >= 500 for r in rows), "duplicate_requests": duplicates, "invalid_requests": invalid,
           "checkout_attempts": len(checkouts), "checkout_succeeded": succeeded, "checkout_failed": len(checkouts) - succeeded,
           "checkout_p50_ms": int(order_p50) if order_p50 is not None and order_p50.is_integer() else order_p50}
    # The load generator pays with random card numbers, and the payment service refuses a few of them by card type
    # ("cannot process visa_electron credit cards"): about 2% of orders fail on a healthy system (fix-v1: 2 of 97 orders
    # after everything was fixed). The frontend answers 500 for them. They are counted, reported, and not held against a fix.
    out.update(observation_stats.page_counts(rows))
    out["checkout_5xx"] = sum(r.status >= 500 for r in checkouts)
    out["other_4xx"] = sum(400 <= r.status < 500 and r.path != CHECKOUT for r in rows)
    out["slow_non_error"] = sum(
        r.took_ms >= 180 and r.status < (300 if r.path == CHECKOUT else 400) for r in rows
    )
    out["card_rejected"] = card
    out["legacy_card_rejected"] = fallback
    out.update(traffic_scope.revisions(), seconds_basis=basis)
    out["excluded_health_lines"] = health
    if not res.ok:
        out["observation_error"] = "frontend_logs_unavailable"
    elif invalid:
        out["observation_error"] = "invalid_request_complete"
    elif prior_invalid or (prior and not prior <= Counter(rows)):
        out["observation_error"] = "inconsistent_frontend_window"
    # healthy on this cluster: no request over 180 ms and no 500 (boutique/hard_validation.json); 2% leaves room for a blip
    out["resolved"] = recovered(out)
    if on_sample is not None and not out.get("observation_error") and rows:
        # Preserve the final poll exactly. No extra Kubernetes request or merge with older polls.
        on_sample(dict(out), tuple(rows), res.stdout)
    return out


def reliable_observation(obs: dict) -> bool:
    """Minimum structural contract of an observation usable by the repair harness."""
    return (
        consistent_observation(obs) and not obs.get("observation_error")
        and type(obs.get("requests")) is int and obs["requests"] > 0
        and type(obs.get("resolved")) is bool
    )


def _errors(obs: dict) -> int:
    """HTTP 500s that are not the payment service refusing a card type."""
    return obs["http_500"] - obs.get("card_rejected", 0)


def _failed_orders(obs: dict) -> int:
    return obs["checkout_failed"] - obs.get("card_rejected", 0)


def _timing(obs: dict) -> str:
    if not observation_stats.valid_clock(obs):
        raise ValueError("invalid observation time basis")
    if obs["summary_revision"] != traffic_scope.SUMMARY_REVISION:
        return f"最近 {obs['seconds']:.0f} 秒"
    basis = obs["seconds_basis"]
    return f"{traffic_scope.CLOCK_LABELS[basis]} {obs['seconds']:.0f} 秒，"


def describe(obs: dict, checkout: bool = False) -> str:
    """The observation as a user/on-call would report it: numbers only, no hint about causes.
    checkout=True (the third bank's prompt) also gives the median time of an order."""
    if obs.get("observation_error") == "inconsistent_frontend_window":
        return "同一时间窗内的前端请求记录损坏、缺失或变化，无法判断用户侧情况。"
    if obs.get("observation_error") == "invalid_request_complete":
        return "前端请求记录不完整或相互矛盾，无法判断用户侧情况。"
    if obs.get("observation_error"):
        return "未能读取前端请求日志，无法判断用户侧情况。"
    if "summary_revision" in obs:
        if obs["summary_revision"] not in traffic_scope.HTTP_SUMMARIES:
            raise ValueError("unsupported observation summary revision")
        prefix = _timing(obs)
        if not obs["requests"]:
            return prefix + "没有可计入用户侧的前端请求。"
        message = (
            f"{prefix}计入用户侧的前端请求共 {obs['requests']} 个，"
            f"其中 {obs['slow_180ms']} 个耗时 ≥180 毫秒（约占 {obs['share_slow']:.1%}）。"
            f"请求耗时中位数 {obs['p50_ms']} 毫秒，90 分位 {obs['p90_ms']} 毫秒，99 分位 {obs['p99_ms']} 毫秒。"
            f"前端返回 HTTP 5xx 共 {obs['http_500']} 次。"
        )
        if checkout and obs.get("checkout_p50_ms") is not None:
            message += f"下单请求耗时中位数 {obs['checkout_p50_ms']} 毫秒。"
        message += f"下单 {obs['checkout_attempts']} 次，失败 {obs['checkout_failed']} 次（非 2xx）。"
        if obs.get("card_rejected"):
            message += f"其中 {obs['card_rejected']} 次前端 HTTP 500 对应卡种拒收"
            message += "（缺少请求编号，按条数估算）。" if obs.get("legacy_card_rejected") else "（按请求编号核对）。"
        if obs["summary_revision"] in (traffic_scope.PAGE_SUMMARY, traffic_scope.SUMMARY_REVISION):
            home, cart = obs.get("home_get_4xx"), obs.get("cart_get_4xx")
            if home or cart:
                message += f"浏览页面时，GET / 返回 4xx 共 {home} 次，GET /cart 返回 4xx 共 {cart} 次。"
        return message
    # Existing unversioned reports must reproduce their original prompts verbatim.
    if not obs["requests"]:
        return f"最近 {obs['seconds']:.0f} 秒前端没有处理任何请求。"
    order = (f"下单请求耗时中位数 {obs['checkout_p50_ms']} 毫秒（正常时约 10 到 20 毫秒）；"
             if checkout and obs.get("checkout_p50_ms") is not None else "")
    return (f"最近 {obs['seconds']:.0f} 秒前端处理了 {obs['requests']} 个请求：{obs['slow_180ms']} 个超过 180 毫秒（占 {obs['share_slow']:.1%}；"
            f"这个系统正常时没有请求超过 180 毫秒），中位数 {obs['p50_ms']} 毫秒，90 分位 {obs['p90_ms']} 毫秒，99 分位 {obs['p99_ms']} 毫秒；"
            f"返回 500 的请求 {obs['http_500']} 个；{order}下单 {obs['checkout_attempts']} 次，失败 {obs['checkout_failed']} 次"
            + (f"（其中 {obs['card_rejected']} 次是支付服务拒收卡种，返回 400：只接受 VISA 或 MasterCard）" if obs.get("card_rejected") else "") + "。")


def snapshot(lc) -> dict:
    """The fields the agent's actions can change, for every Service and Deployment, as they are now."""
    items = (lc._json(["-n", NS, "get", "services,deployments"]) or {}).get("items", [])
    return {(i["kind"], i["metadata"]["name"]): lc._shape(i) for i in items if (i["kind"], i["metadata"]["name"]) in lc._baseline()}


def _slow_fraction(obs: dict) -> Fraction | None:
    """Use exact counts. Only older summaries may lack the numerator."""
    n = obs.get("requests")
    if "requests" in obs and (type(n) is not int or n < 0):
        raise ValueError("invalid request count")
    if "slow_180ms" in obs:
        slow = obs["slow_180ms"]
        if type(slow) is not int or n is None or not 0 <= slow <= n:
            raise ValueError("invalid slow request count")
        return Fraction(slow, n) if n else None
    if "traffic_scope" in obs:
        raise ValueError("missing slow request count")
    share = obs.get("share_slow")
    if share is None:
        return None
    if type(share) not in (int, float) or not 0 <= share <= 1:
        raise ValueError("invalid legacy share")
    return Fraction(str(share))


def page_warning(before, after):
    """Explain a page veto without inferring success from missing requests."""
    if (
        reliable_observation(before) and reliable_observation(after)
        and before.get("observation_revision") == after.get("observation_revision")
    ):
        return observation_stats.page_veto(before, after)
    return None


def improved(before: dict, after: dict) -> bool:
    """Did users get better off between two observations? Errors gone, or the share of slow requests at least halved
    (a smaller change is within what the share does on its own from one window to the next)."""
    # A quiet or truncated window can look very fast. Keep accepting old summary-only records
    # without request counts, while requiring a real sample from current observations.
    if not consistent_observation(before) or not consistent_observation(after):
        return False
    if before.get("observation_revision") != after.get("observation_revision"):
        return False
    if before.get("observation_error") or after.get("observation_error"):
        return False
    if any("traffic_scope" in row for row in (before, after)) and not (
        before.get("traffic_scope") == after.get("traffic_scope") == traffic_scope.CURRENT
    ):
        return False
    try:
        b, a = _slow_fraction(before), _slow_fraction(after)
    except ValueError:
        return False
    if observation_stats.page_veto(before, after):
        return False
    if after.get("requests", 30) < 30:
        return False
    # Legacy summaries omit attempts. When counts exist, require a successful order even if
    # every observed failure was a normal card rejection.
    if "checkout_attempts" in after and after["checkout_attempts"] <= after["checkout_failed"]:
        return False
    order_ms = after.get("checkout_p50_ms")
    old_ms = before.get("checkout_p50_ms")
    for value in (old_ms, order_ms):
        if value is not None and (type(value) not in (int, float) or not 0 <= value < 2**63):
            return False
    # A newly slow checkout can hide behind a vastly faster homepage. Failed orders
    # becoming successful (but slow) are still a partial improvement, only
    # when the previously observed failures have actually disappeared.
    if (order_ms is not None and order_ms > CHECKOUT_P50_LIMIT_MS and old_ms is not None
            and old_ms <= CHECKOUT_P50_LIMIT_MS and not (_failed_orders(before) > 0 and _failed_orders(after) == 0)):
        return False
    if after.get("resolved"):
        return (_errors(after) == 0 and _failed_orders(after) == 0
                and (order_ms is None or order_ms <= CHECKOUT_P50_LIMIT_MS))
    current = "observation_revision" in before
    if current and observation_stats.regression(before, after):
        return False
    # "no failed order" only counts when somebody ordered, and "no 500" only when the frontend served requests
    previous_errors = _errors(before) + observation_stats.page_refusals(before)
    errors_gone = ((previous_errors > 0 and _errors(after) == 0 and _failed_orders(after) == 0 and after.get("requests", 1) >= 30 and
                    (_failed_orders(before) == 0 or after.get("checkout_attempts", 1) >= 1))
                   or (_failed_orders(before) > 0 and _failed_orders(after) == 0 and after.get("checkout_attempts", 1) >= 1 and _errors(after) <= _errors(before)))
    # Rounded shares are for display. Even 4/30 -> 2/30 renders as 0.133 -> 0.067.
    faster = (b is not None and a is not None and 25 * b >= 1 and 2 * a <= b
              and _errors(after) <= _errors(before) and _failed_orders(after) <= _failed_orders(before)
              and (not current or observation_stats.non_error_latency_improved(before, after)))
    return bool(errors_gone or faster)


def restore_baseline(lc) -> list[str]:
    """Undo whatever the agent changed: every Deployment and Service back to the release manifest's replicas,
    environment, CPU limit, selector and targetPort (the same fields the health check compares)."""
    return restore_to(lc, lc._baseline())


def restore_to(lc, target: dict) -> list[str]:
    """Put every Service and Deployment back to `target` (a snapshot() or the manifest baseline)."""
    done = []
    live = {(i["kind"], i["metadata"]["name"]): i for i in (lc._json(["-n", NS, "get", "services,deployments"]) or {}).get("items", [])}
    for (kind, name), want in target.items():
        if (kind, name) not in live:
            continue
        got = lc._shape(live[(kind, name)])
        cmds = []
        if kind == "Deployment":
            # Remove only containers added since the snapshot, not a sidecar already present at the start of this round.
            extra = [n for n in got.get("extra_containers", []) if n and n not in want.get("extra_containers", [])]
            if extra:
                cmds.append(["-n", NS, "patch", "deployment", name, "--type=strategic", "-p", json.dumps(
                    {"spec": {"template": {"spec": {"containers": [{"name": n, "$patch": "delete"} for n in extra],
                                                    "volumes": [{"name": n, "$patch": "delete"} for n in extra]}}}})])
            env = [f"{k}-" for k in got["env"] if k not in want["env"]] + [f"{k}={v}" for k, v in want["env"].items() if got["env"].get(k) != v]
            if env:
                cmds.append(["-n", NS, "set", "env", f"deployment/{name}", *env, _container_flag(name)])
            if want["cpu_limit"] and (got["cpu_limit"] != want["cpu_limit"] or got.get("cpu_request") != want.get("cpu_request")):
                cmds.append(["-n", NS, "set", "resources", f"deployment/{name}", f"--limits=cpu={want['cpu_limit']}",
                             *([f"--requests=cpu={want['cpu_request']}"] if want.get("cpu_request") else []), _container_flag(name)])
            if got["replicas"] != want["replicas"]:
                cmds.append(["-n", NS, "scale", f"deployment/{name}", f"--replicas={want['replicas']}"])
        else:
            if got["selector"] != want["selector"]:
                cmds.append(["-n", NS, "patch", "service", name, "--type=merge", "-p", json.dumps({"spec": {"selector": want["selector"]}})])
            for i, port in enumerate(want["targetPorts"]):
                if i < len(got["targetPorts"]) and got["targetPorts"][i] != port:
                    cmds.append(["-n", NS, "patch", "service", name, "--type=json", "-p",
                                 json.dumps([{"op": "replace", "path": f"/spec/ports/{i}/targetPort", "value": port}])])
        for args in cmds:
            res = lc._run(args, 60)
            done.append(f"{kind}/{name}: {' '.join(args[2:5])} -> {'ok' if res.ok else res.stderr.strip()[:120]}")
    return done


def recover(lc) -> list[str]:
    """Clean up after a run that was killed before its own reset (Ctrl+C, a closed terminal): remove the fault injector,
    put every Service and Deployment back to the release manifest, wait for the rollouts. Safe to call on a clean namespace."""
    from triage.lifecycle import EnvironmentError_

    done = []
    present = resource_present(lc._run, "pod", "net-injector", namespace="infra-tools")
    if present is None:
        raise EnvironmentError_("cannot inspect net-injector before recovery")
    if present:
        res = lc._run(["-n", "infra-tools", "delete", "pod", "net-injector", "--ignore-not-found", "--wait=true", "--timeout=90s"], 120)
        if not res.ok or resource_present(lc._run, "pod", "net-injector", namespace="infra-tools") is not False:
            raise EnvironmentError_("cannot confirm net-injector removal")
        done.append("net-injector removed")
    done += restore_baseline(lc)
    if done:
        for name in BOUTIQUE_DEPLOYMENTS:
            lc._run(["-n", NS, "rollout", "status", f"deployment/{name}", "--timeout=140s"], 150)
    return done
