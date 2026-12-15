"""Check the owner of recommendation detail calls against the pinned application.

Local notes only. A deployment tag is a version hint, not a digest or a transaction trace.
"""

from __future__ import annotations

import re

from triage.holmes_io import parse_object
from triage.log_preview import split_output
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
_IDS = re.compile(r"\[Recv ListRecommendations\] product_ids=\[('[A-Z0-9]{10}'(?:, '[A-Z0-9]{10}'){0,4})\]")


def _version(args, body):
    """Read only pod tables with a direct image field and no ambiguous targets."""
    if (
        args.get("namespace") != "boutique"
        or args.get("kind") != "pods"
        or not isinstance(args.get("columns"), str)
    ):
        return None
    columns = args["columns"].split(",")
    if not columns or columns[0] != "NAME:.metadata.name" or columns[-1] != "IMG:.spec.containers[0].image":
        return None
    table = parse_object(body)
    scope = table.get("scope")
    rows = table.get("rows")
    if (
        not isinstance(scope, dict)
        or scope.get("namespace") != "boutique"
        or not isinstance(rows, list)
        or not isinstance(table.get("header"), str)
        or table["header"].split() != [x.split(":")[0] for x in columns]
        or table.get("stderr")
    ):
        return None
    seen = {}
    for row in rows:
        if not isinstance(row, str) or len(parts := row.split()) != len(columns):
            return None
        for name in ("frontend", _REC):
            if not re.fullmatch(name + r"-[a-z0-9]+-[a-z0-9]+", parts[0]):
                continue
            if name in seen or parts[-1] != _REGISTRY + name + ":" + _VERSION:
                return False
            seen[name] = parts[0]
    return seen.get(_REC) if len(seen) == 2 else None


def _returned(body, pod):
    lines, footer = split_output(body)
    if not footer:
        return None
    for key, wanted in (("Pod", pod), ("Namespace", "boutique")):
        if [line for line in footer.splitlines() if line.startswith(f"- {key}:")] != [f"- {key}: {wanted}"]:
            return None
    counts = []
    for line in lines.splitlines():
        if not line.strip():
            continue
        row = parse_object(line)
        if row.get("name") != _REC + "-server" or not isinstance(row.get("message"), str):
            return None
        match = _IDS.fullmatch(row["message"])
        if not match:
            return None
        ids = match[1].split(", ")
        if len(set(ids)) != len(ids):
            return None
        counts.append(len(ids))
    return counts


def inspect(record, trace):
    """Require one explicit caller premise plus matching pod, image and list evidence."""
    if trace.get("state") not in ("review", "no_flags"):
        return None
    report = parse_report(record)
    if not report:
        return None
    claims = []
    items = [(f"unexplained.{i}", x) for i, x in enumerate(report.get("unexplained", []))]
    for field, attr in (("root_causes", "cause"), ("not_causes", "why")):
        items.extend((f"{field}.{i}", x.get(attr)) for i, x in enumerate(report.get(field, [])))
    for key, sentence in items:
        if isinstance(sentence, str) and (
            m := _ATTRIBUTION.match(sentence.strip()) or _DIRECT.fullmatch(sentence.strip())
        ):
            claims.append((key, int(m[1])))
    if len(claims) != 1:
        return None
    field, n = claims[0]
    mentions = [c for c in trace["claims"] if c["services"] == [_REC]]
    if len(mentions) != 1:
        return None
    related = mentions[0]["id"]
    section, index = related.split(".")
    object_claim = report[section][int(index)]
    messages = record.get("messages") or record.get("conversation_history")
    requests = {
        q["id"]: q
        for m in messages
        if isinstance(m, dict) and m.get("role") == "assistant"
        for q in (m["tool_calls"] if isinstance(m.get("tool_calls"), list) else [])
        if isinstance(q, dict) and isinstance(q.get("id"), str)
    }
    responses = {
        m["tool_call_id"]: m["content"] for m in messages if isinstance(m, dict) and m.get("role") == "tool"
    }
    image = None
    pages = []
    for event in trace["events"]:
        if event["status"] != "success" or not event["visible_from"] or event["visible_from"] > trace["turns"]:
            continue
        cid = record["tool_calls"][event["call"] - 1]["tool_call_id"]
        args = _arguments(requests[cid]) or {}
        body = _log_body(responses[cid])
        ref = {"call": event["call"], "visible_from": event["visible_from"]}
        try:
            if event["tool"] == "kubernetes_tabular_query":
                target = _version(args, body)
                if target is False or (target and image and target != image[0]):
                    return None
                if target and (not image or ref["visible_from"] < image[1]["visible_from"]):
                    image = (target, ref)
            elif event["tool"] == "fetch_pod_logs" and event.get("service") == _REC and event.get("boutique"):
                pod = args.get("pod_name")
                if not isinstance(pod, str) or any(
                    args.get(k) for k in ("container", "container_name", "previous", "all_containers")
                ):
                    continue
                counts = _returned(body, pod)
                if counts and set(counts) == {n}:
                    pages.append((pod, {**ref, "rows": len(counts)}))
        except (ValueError, RecursionError):
            continue
    if not image or not re.search(
        r"(?<![a-z0-9-])" + re.escape(image[0]) + r"(?![a-z0-9-])", object_claim["object"]
    ):
        return None
    matches = [ref for pod, ref in pages if pod == image[0]]
    if not matches:
        return None
    version = image[1]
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
