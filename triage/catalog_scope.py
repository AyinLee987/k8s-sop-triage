"""Check the owner of recommendation detail calls against the pinned application.

Local notes only. A deployment tag is a version hint, not a digest or a transaction trace.
"""

from __future__ import annotations

import re

from triage import recommendation_match, tool_evidence
from triage.frontend_failures import visible_log_pages
from triage.holmes_io import evidence_history, parse_object
from triage.trajectory import _arguments, _log_body, parse_report

_REC = "recommendationservice"
_REGISTRY = "us-central1-docker.pkg.dev/google-samples/microservices-demo/"
_VERSION = "v0.10.3"
# Distinguish "via recommendations" from the specific claim about who sent a call.
_ATTRIBUTION = re.compile(
    r"^recommendationservice\s*的\s*~?[0-9]+(?:\.[0-9]+)?(?:[-–~至][0-9]+(?:\.[0-9]+)?)?\s*(?:ms|s|毫秒|秒)\s*中[，,]"
    r"\s*多少来自它对\s*productcatalog(?:service)?\s*的\s*([1-9][0-9]?)\s*次\s*GetProduct[、，,]"
    r"\s*多少来自它自身(?:应用)?处理"
)
_DIRECT = re.compile(
    r"^recommendationservice\s*(?:内部|自身)?\s*(?:向\s*productcatalog(?:service)?\s*)?"
    r"(?:依次|逐个|串行)?(?:调用|发起|执行)了?\s*([1-9][0-9]?)\s*次\s*GetProduct(?:[。.]|[，,]\s*耗时[^。]*[。]?)?$"
)


_RETRACTION = re.compile(
    r"撤回|错误|纠正|有误|不能这么说|无此依据|没有依据|并非|更正|不成立|不正确|不对|反例|旧说|"
    r"误以为|误解|不应|否认|假设|仅为示例|引用|前文所述|此前认为|说法不|误区|不是|说反|原说|"
    r"若|假如|实际由|实际上由|实为|上(?:述|面)(?:是|的)?(?:误|错)|[“”「」『』]"
)
_QUOTED = re.compile(r"^\s*(?:>|[‘'\"＂]|~{2})|(?:^|[。！？])\s*(?:原文|引文|例子|误判|旧结论)")


def _assertions(report):
    for i, text in enumerate(report.get("unexplained", ())):
        yield f"unexplained.{i}", text
    for section, key in (("root_causes", "cause"), ("not_causes", "why")):
        for i, item in enumerate(report.get(section, ())):
            yield f"{section}.{i}.{key}", item.get(key)


def _premise(report, content):
    hits = []
    for field, text in _assertions(report):
        if not isinstance(text, str):
            continue
        value = text.strip()
        match = _ATTRIBUTION.match(value) or _DIRECT.fullmatch(value)
        if not match:
            continue
        if (
            len(value) > 400
            or not value.isprintable()
            or _RETRACTION.search(value)
            or (value[match.end() :] and value[match.end()] not in "，,、?？。；;（(")
        ):
            return None
        hits.append({"kind": "caller", "field": field, "items": int(match[1])})
    if line := recommendation_match.claim_line(content):
        rows = content.splitlines()
        row = rows[line - 1]
        if (
            len(row) > 512
            or _QUOTED.search(row)
            or _RETRACTION.search(row)
            or re.search(r"没说|不认为|不可|不能|说过|原先|推翻|质疑|反驳|曾以为|未必|猜测", row)
            or any(_RETRACTION.search(x) or _QUOTED.search(x) for x in rows[max(0, line - 2) : line + 1])
        ):
            return None
        hits.append({"kind": "product_route", "field": "preamble", "line": line})
    return hits[0] if len(hits) == 1 else None


def _version_rows(args, body, *, aliases=False):
    """Read only pod tables with a direct image field and no ambiguous targets."""
    if (
        args.get("namespace") != "boutique"
        or args.get("kind") != "pods"
        or not isinstance(args.get("columns"), str)
    ):
        return None
    columns = args["columns"].split(",")
    paths = [col.partition(":")[2].strip() for col in columns]
    names = [col.partition(":")[0].strip() for col in columns]
    if aliases:
        identities = [i for i, path in enumerate(paths) if path == ".metadata.name"]
        pictures = [i for i, path in enumerate(paths) if path == ".spec.containers[0].image"]
    else:
        identities = [0] if columns[0] == "NAME:.metadata.name" else []
        pictures = [
            i for i, col in enumerate(columns)
            if col in ("IMG:.spec.containers[0].image", "IMAGE:.spec.containers[0].image")
        ]
        names = [col.split(":")[0] for col in columns]
    if len(identities) != 1 or len(pictures) != 1 or len(set(names)) != len(names):
        return None
    table = parse_object(body)
    scope = table.get("scope")
    rows = table.get("rows")
    if (
        not isinstance(scope, dict)
        or scope.get("namespace") != "boutique"
        or not isinstance(rows, list)
        or not isinstance(table.get("header"), str)
        or table["header"].split() != names
        or table.get("stderr")
    ):
        return None
    seen = {}
    for row in rows:
        if not isinstance(row, str) or len(parts := row.split()) != len(columns):
            return None
        pod = parts[identities[0]]
        for name in ("frontend", _REC):
            if not re.fullmatch(name + r"-[a-z0-9]+-[a-z0-9]+", pod):
                continue
            if name in seen or parts[pictures[0]] != _REGISTRY + name + ":" + _VERSION:
                return False
            seen[name] = pod
    return seen


def _version(args, body):
    seen = _version_rows(args, body)
    if seen is False:
        return False
    return seen if seen and len(seen) == 2 else None


def observed_images(record, events, turns):
    """Only directly linked Pod tables visible no later than the indicated turn."""
    messages = evidence_history(record)
    if not messages:
        return None
    requests = {
        q["id"]: q
        for m in messages
        if isinstance(m, dict) and m.get("role") == "assistant"
        for q in (m["tool_calls"] if isinstance(m.get("tool_calls"), list) else [])
        if isinstance(q, dict) and isinstance(q.get("id"), str)
    }
    responses = {
        m["tool_call_id"]: m for m in messages if isinstance(m, dict) and m.get("role") == "tool"
    }
    image = None
    for event in events:
        if event["status"] != "success" or not event["visible_from"] or event["visible_from"] > turns:
            continue
        cid = record["tool_calls"][event["call"] - 1]["tool_call_id"]
        args = _arguments(requests[cid]) or {}
        body = _log_body(responses[cid]["content"])
        ref = {"call": event["call"], "visible_from": event["visible_from"]}
        try:
            if event["tool"] == "kubernetes_tabular_query":
                tool = record["tool_calls"][event["call"] - 1]
                if tool_evidence.problem(tool, args, responses[cid], body):
                    continue
                target = _version(args, body)
                if target is False or (target and image and target != image[0]):
                    return None
                if target and (not image or ref["visible_from"] < image[1]["visible_from"]):
                    image = (target, ref)
        except (ValueError, RecursionError):
            continue
    return image


def inspect(record, trace):
    """Require one explicit caller premise plus matching pod, image and list evidence."""
    if trace.get("state") not in ("review", "no_flags"):
        return None
    report = parse_report(record)
    if not report:
        return None
    claim = _premise(report, record.get("result", record.get("analysis")))
    if not claim:
        return None
    line = claim.get("line")
    mentions = [c for c in trace["claims"] if c["services"] == [_REC]]
    if len(mentions) != 1:
        return None
    related = mentions[0]["id"]
    section, index = related.split(".")
    object_claim = report[section][int(index)]
    image = observed_images(record, trace["events"], trace["turns"])
    if not image:
        return None
    pods, version = image
    pages = []
    for event, body, footer in visible_log_pages(record, trace["events"], pods):
        service = event["service"]
        pod = pods[service]
        if not footer or f"- Pod: {pod}" not in footer.splitlines():
            continue
        try:
            clean = recommendation_match.page_body(body, pod, service)
        except (ValueError, RecursionError):
            continue
        if clean:
            pages.append((event, clean))
    if line is not None:
        if section != "not_causes":
            return None
        return recommendation_match.note(pages, line, related, trace["turns"], version, _VERSION)
    field, n = claim["field"], claim["items"]
    if not field.startswith(("unexplained.", related + ".")):
        return None
    if not re.search(
        r"(?<![a-z0-9-])" + re.escape(pods[_REC]) + r"(?![a-z0-9-])", object_claim["object"]
    ):
        return None
    matches = []
    for event, body in pages:
        if event["service"] != _REC:
            continue
        try:
            identifiers = [
                recommendation_match.identifiers(parse_object(row)) for row in body.splitlines() if row.strip()
            ]
        except (ValueError, RecursionError):
            continue
        if identifiers and all(ids and len(ids) == n for ids in identifiers):
            matches.append(
                {"call": event["call"], "visible_from": event["visible_from"], "rows": len(identifiers)}
            )
    if not matches:
        return None
    return {
        "version_hint": _VERSION,
        "image_table": version,
        "lists": matches,
        "items": n,
        "context_from": max(version["visible_from"], min(row["visible_from"] for row in matches)),
        "claim_turn": trace["turns"],
        "field": field,
        "review_related": related,
        "correction": (
            f"若运行镜像与 {_VERSION} 源码一致，推荐服务查一次 ListProducts。"
            f"收到 {n} 个推荐编号后，frontend 才逐个调用 GetProduct，中途失败会停止。"
            "仅凭现有列表和页面耗时，无法分摊推荐服务内部耗时与前端后续查询耗时。"
            "需按同一请求核对 ListRecommendations 及各次 GetProduct 的调用方和起止时间。"
        ),
    }


def markdown(note):
    if note.get("kind") == "product_route":
        return recommendation_match.markdown(note)
    table = note["image_table"]
    rows = "、".join(f"#{p['call']}（第 {p['visible_from']} 轮可见，{p['rows']} 行）" for p in note["lists"])
    return "\n".join(
        [
            "## 推荐详情查询由谁发起",
            "",
            (
                f"第 {note['claim_turn']} 轮最终报告的 {note['field']} 把 GetProduct 的调用方写成推荐服务。"
                f"请核对 {note['review_related']} 的时长归属。若没有分段证据，应保留不确定性。"
            ),
            "",
            (
                f"镜像标签来自 #{table['call']}，第 {table['visible_from']} 轮可见。推荐列表来自 {rows}，"
                f"每行含 {note['items']} 个编号。日志页可能重叠，不能相加或当作实际 RPC 次数。"
            ),
            "",
            (
                f"最早在第 {note['context_from']} 轮已有版本和列表线索。源码校对发生在事后，"
                "无法据此认定调查者在这一轮已经选错。"
            ),
            "",
            "**建议改写**　" + note["correction"],
            "",
        ]
    )
