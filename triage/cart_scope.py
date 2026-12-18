"""Local evidence check for a duration that explicitly includes the cart write path.

A method entry is not a completed HTTP request. No records are borrowed from
another run and no claim about a missing RPC duration is inferred from a GET.
"""

from __future__ import annotations

import re

from triage.frontend_failures import _ns, visible_log_pages
from triage.holmes_io import parse_object
from triage.log_preview import clipped
from triage.trajectory import parse_report

_SOURCES = ("frontend", "cartservice")
_ADD = re.compile(r"(?<![A-Za-z0-9_])AddItem(?:Async)?(?![A-Za-z0-9_])|加购", re.IGNORECASE)
_MS = re.compile(r"[0-9]\s*(?:ms\b|ms(?=[\u4e00-\u9fff])|毫秒)", re.IGNORECASE)
_ENTRY = re.compile(r"AddItemAsync called with userId=[^,\s]+, productId=[^,\s]+, quantity=[0-9]+")
_LIMIT = re.compile(r"Display: Showing latest ([0-9,]+) of ([0-9,]+) (?:filtered )?logs \(([0-9,]+) omitted\)")


# A duration needs its own subject. Do not borrow the timing of a
# neighbouring read just because an AddItem entry was also mentioned.
_UNCERTAIN = re.compile(
    r"没有|待查|待测|缺少|不|并非|无|未|假设|可能|如果|推测|待核|存疑|传言|"
    r"排除|除外|除去|例外|忽略|反例|除[了开]? *(?:AddItem|加购)|以外|先前|此前|撤回|推翻|否认|误判|"
    r"假如|若|是否|待确认|猜测|估算|疑似|例如|比如|缺乏|仅有入口|只看到入口|的话|错误|假定|设想|或许|[?？]|"
    r"预计|预估|推断|需验证|需确认|需核|待定|撤销|误读|误以为|仍缺|有待|也许|待验|仅假定|怀疑|假想|或为",
    re.IGNORECASE,
)
_GROUP = re.compile(
    r"每一?[个次笔种][\u4e00-\u9fff A-Za-z-]{0,20}?(?:调用|请求|方法|操作|RPC)\s*"
    r"(?:（([^（）()]{1,100})）|\(([^（）()]{1,100})\))",
    re.IGNORECASE,
)
_MEMBER = re.compile(
    r"(?:也|还)?(?:包括|包含|含)?\s*(?:GetCart|EmptyCart|AddItem|加购)(?:Async)?"
    r"(?:\s*(?:等|在内|路径|操作|调用|请求|方法|写入|读写|等操作|等方法|等路径))?",
    re.IGNORECASE,
)
_NUMBER = r"[0-9]{1,5}(?:\.[0-9]{1,3})?"
_TIMED = re.compile(
    r"\s*(?:的|每次|调用|操作|请求|RPC)?\s*(?:(?:相比|相较|比)于?(?:基线|原先|原来|平时))?"
    r"\s*(?:都|均|各|稳定|均稳定|都稳定|平均)?\s*"
    r"(?:耗时|用时|延迟|等待|变慢|慢|增加|多出|多等|多花|要花|处理时长|多耗时|额外耗时|耗时增加|耗时多出)"
    r"\s*(?:了|为|达|约为|了约|约|大约|足足|稳定多出约)?\s*"
    + _NUMBER
    + r"(?:\s*(?:[-–—~～]|至|到)\s*"
    + _NUMBER
    + r")?\s*(?:ms|毫秒)"
    r"(?=$|[，,。：:、；; \t]|左右|以上|以下)",
    re.IGNORECASE,
)


_DURATION = _NUMBER + r"\s*(?:ms|毫秒)"
_CHANGE = re.compile(
    r"\s*(?:耗时|用时|延迟)?\s*(?:由|从)\s*"
    + _DURATION
    + r"\s*(?:变为|变成|升至|上升至|增加到|增至|降至|下降至|减少到)\s*"
    + _DURATION
    + r"(?:左右)?",
    re.IGNORECASE,
)
_ALLOCATED = re.compile(
    r"(?:多出|额外)(?:来)?的\s*" + _DURATION + r"\s*(?:都|全部|全)?(?:花|用)在(?:了)?\s*",
    re.IGNORECASE,
)


def timing_claim(text):
    """Recognize one explicit write duration or a qualified per-call list."""
    if type(text) is not str or len(text) > 4096:
        return None
    if re.search(r"撤回|撤销|推翻|否认|只测到|仅测到|实际只测|有待验证|仍需验证|误读|不成立", text):
        return None
    matches = []
    for sentence in re.split(r"[。；;\n]", text):
        sentence = " ".join(sentence.split())
        if not (add := _ADD.search(sentence)):
            continue
        if _UNCERTAIN.search(sentence):
            return None
        if len(_ADD.findall(sentence)) != 1:
            continue
        if re.search(
            r"(?:比|较|相比于|相对于|比起|较之|相对|相较于|快于|慢于|对比|相比)\s*$", sentence[: add.start()]
        ):
            return None
        spans = len(_MS.findall(sentence))
        if spans == 2 and _CHANGE.fullmatch(sentence, add.end()):
            matches.append("change")
            continue
        if spans != 1:
            continue
        if _ALLOCATED.fullmatch(sentence, 0, add.start()) and add.end() == len(sentence):
            matches.append("allocation")
            continue
        if _TIMED.match(sentence, add.end()):
            matches.append("direct")
            continue
        for group in _GROUP.finditer(sentence):
            if not group.start() < add.start() < group.end() or not _TIMED.match(sentence, group.end()):
                continue
            names = re.split(r"[,，、/]", group[1] or group[2])
            if all(_MEMBER.fullmatch(name.strip()) for name in names):
                matches.append("group")
    return matches[0] if len(matches) == 1 else None


def _claim(raw, trace):
    report = parse_report(raw)
    if not report:
        return None
    candidates = []
    for claim in trace["claims"]:
        key = claim["id"]
        if not key.startswith("root_causes.") or claim["services"] != ["cartservice"]:
            continue
        cause = report["root_causes"][int(key.split(".")[1])].get("cause")
        if timing_claim(cause):
            candidates.append(key)
    return candidates[0] if len(candidates) == 1 else None


def _omitted(footer, n):
    displays = [s for s in footer.splitlines() if s.startswith("Display:")]
    if len(displays) == 1 and (m := _LIMIT.fullmatch(displays[0])):
        counts = [int(v.replace(",", "")) for v in m.groups() if len(v) <= 13 and v.replace(",", "").isdigit()]
        if len(counts) == 3 and counts[0] == n and counts[0] + counts[2] == counts[1]:
            return counts[2]
    return None


def _timings(body, known):
    """Count request completions once, even across overlapping pages. Keep identities in memory."""
    fresh = {"cart": [], "checkout": []}
    for line in body.splitlines():
        if not line.lstrip().startswith("{") and "/cart" not in line and "request complete" not in line:
            continue
        row = parse_object(line)
        if row.get("message") != "request complete":
            continue
        path = row.get("http.req.path")
        method = row.get("http.req.method")
        if not isinstance(method, str) or not isinstance(path, str) or not method.strip() or not path.strip():
            raise ValueError("unscoped HTTP completion")
        if path == "/cart" and method == "POST":
            return None
        target = (method, path)
        if target == ("GET", "/cart"):
            bucket = "cart"
        elif target == ("POST", "/cart/checkout"):
            bucket = "checkout"
        else:
            continue
        status, ms = row.get("http.resp.status"), row.get("http.resp.took_ms")
        req, stamp = row.get("http.req.id"), _ns(row.get("timestamp"))
        if (
            type(status) is not int
            or not 100 <= status <= 599
            or type(ms) is not int
            or not 0 <= ms <= 60000
            or not isinstance(req, str)
            or not req.strip()
            or stamp is None
        ):
            raise ValueError("incomplete observation")
        item = (bucket, status, stamp, ms)
        if req in known:
            if known[req] != item:
                raise ValueError("conflicting completion")
            continue
        known[req] = item
        if status == 200:
            fresh[bucket].append(ms)
    return {k: {"n": len(v), "min_ms": min(v), "max_ms": max(v)} for k, v in fresh.items() if v}


def inspect(record, trace):
    """Report a local coverage gap, never downgrade a mechanism or change grades."""
    if trace.get("state") not in ("review", "no_flags") or not (key := _claim(record, trace)):
        return None
    # Reject incomplete or inconsistent success pages. A filtered but well-formed
    # reply can show usable observations without covering all requests.
    wanted = {
        e["call"]
        for e in trace["events"]
        if e.get("tool") == "fetch_pod_logs"
        and e.get("service") in _SOURCES
        and e.get("boutique")
        and e["status"] == "success"
    }
    entries = []
    pages = []
    known = {}
    try:
        for ev, body, footer in visible_log_pages(record, trace["events"], _SOURCES):
            if not footer or clipped(body):
                return None
            wanted.remove(ev["call"])
            ref = {"call": ev["call"], "visible_from": ev["visible_from"]}
            if ev["service"] == "cartservice":
                found = [s for s in body.splitlines() if _ADD.search(s)]
                if any(not _ENTRY.fullmatch(line) for line in found):
                    return None
                if found:
                    entries.append({**ref, "entries": len(found)})
            else:
                timings = _timings(body, known)
                if timings is None:
                    return None
                if timings:
                    pages.append(
                        {**ref, "timings": timings, "omitted": _omitted(footer, len(body.splitlines()))}
                    )
    except (ValueError, RecursionError):
        return None
    if wanted or not entries or not pages:
        return None
    return {"claim": key, "reported_at": trace["turns"], "entries": entries, "pages": pages}


def markdown(note):
    labels = {"cart": "GET /cart", "checkout": "POST /cart/checkout"}
    lines = [
        "## 加购耗时的证据范围",
        "",
        f"第 {note['reported_at']} 轮提交的 {note['claim']} 在描述耗时时明确提到加购。可核对的前端日志没有 POST /cart 的完成行。下列耗时均为 HTTP 200，按请求标识去重。",
        "",
        "| 工具调用 | 首次可见轮次 | 可核实的内容 |",
        "|---|---:|---|",
    ]
    for row in sorted(note["entries"] + note["pages"], key=lambda r: (r["visible_from"], r["call"])):
        if "entries" in row:
            text = f"AddItemAsync 入口 {row['entries']} 行，没有完成时长"
        else:
            text = "、".join(
                f"{labels[k]} 共 {v['n']} 次，{v['min_ms']}–{v['max_ms']} ms" for k, v in row["timings"].items()
            )
            if row["omitted"]:
                text += f"。该页另有 {row['omitted']:,} 行未展示"
        lines.append(f"| #{row['call']} | {row['visible_from']} | {text} |")
    lines.extend(
        [
            "",
            "各页的加购入口可能重复。会话中也可能有多次加购和下单，不能从相邻请求的间隔推算一次加购耗时。",
            "",
            "**建议改写**　保留购物车路径的排查结论。加购发生过，耗时增量仍待核对。已看到的浏览和下单耗时不能直接套用到加购。",
            "",
            "**优先补查**　在同一事故窗口查询前端 POST /cart 的 302 完成行，排除 /cart/checkout 和重定向后的 GET。对照同路由健康窗口，再比较加购与读取的变化。HTTP 耗时仍包含商品查询，要定位到缓存还需同一调用的读写分段计时。",
            "",
            "这是提交时可见的证据缺口。因为窗口或过滤条件可能不同，不能据此认定某次查询是首错，也不能保证当时补查一定能得到记录。",
            "",
        ]
    )
    return "\n".join(lines)
