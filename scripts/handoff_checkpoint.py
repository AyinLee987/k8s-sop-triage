"""R250. Two one-shot handoff records. No Kubernetes actions and no answer key."""

from __future__ import annotations

import json
import re
import time

DIRECT = "A"
PROMPT = """在最终报告前，另用 oncall.draft 和 oncall.revisions 各记录一次内部交接版本。这两个工具只登记本次交接，不查集群，不占 32 次查询，也不延长 12 分钟总时限。
完成取证后、写最终报告前，把你现在准备放进最终 JSON 的 root_causes 按当前顺序交给 oncall.draft，items 每项提供原表的 object、role、cause、explains 四个文字字段，尚未决定可以交空列表。请提前留足复核和写报告的时间。交初稿后不再取证，按工具回执使用 oncall.revisions，再按原格式直接交卷。两次登记都不需要写推理过程。"""
FURTHER = """在 oncall.revisions 的 items 里按初稿顺序登记准备改动的项。index 是从 1 开始的原序号，quote 从该项 cause 或 explains 中逐字引一句可定位原文，basis 用一句话注明可核查的具体证据，action 为 remove 移出根因表或 revise 修改后保留。如果没有改动，交空数组。然后按原工单要求写完整报告，保留有依据的观察。"""
REVIEW = {
    "B": "初稿已登记。请按原工单要求再读一遍，确认最终要交的版本。允许保留不变或修订。"
    + FURTHER,
    "C": "初稿已登记。请主动寻找自己最早写错的归因。逐项核对证据实际解释了哪个症状，是否足以把它放在根因表里。若发现问题，从最早出错的一项开始记录修正，证据充分的不动。"
    + FURTHER,
}
FINISH = "本次复核已登记。请按原工单格式给出完整最终报告，勿再调用工具。"
DRAFT = {
    "object": "string",
    "role": ["primary", "secondary"],
    "cause": "string",
    "explains": "string",
}
CHANGE = {
    "index": "integer",
    "quote": "string",
    "basis": "string",
    "action": ["remove", "revise"],
}
LIMIT = 12
SENSITIVE = re.compile(
    r"BEGIN [A-Z ]*PRIVATE KEY|Bearer [a-zA-Z0-9._-]{12,}|sk-[a-zA-Z0-9]{25,}"
)


def description(name, details, fields):
    shape = {
        "type": "object",
        "properties": {
            k: {"type": "string", "enum": v} if isinstance(v, list) else {"type": v}
            for k, v in fields.items()
        },
        "additionalProperties": False,
        "required": list(fields),
    }
    return {
        "name": name,
        "description": details,
        "inputSchema": {
            "type": "object",
            "properties": {
                "items": {"type": "array", "items": shape, "maxItems": LIMIT}
            },
            "additionalProperties": False,
            "required": ["items"],
        },
        "annotations": {
            "readOnlyHint": False,
            "destructiveHint": False,
            "idempotentHint": False,
            "openWorldHint": False,
        },
    }


def tools(arm):
    if arm == DIRECT:
        return []
    if arm not in REVIEW:
        raise ValueError("Unknown handoff.")
    return [
        description("draft", "登记一次当前根因清单。提交后停止查询。", DRAFT),
        description("revisions", "按初稿顺序登记改动，无变动时交空数组。", CHANGE),
    ]


def validate(items, fields):
    if type(items) is not list or len(items) > LIMIT:
        raise ValueError("Expected up to 12 rows.")
    for row in items:
        if type(row) is not dict or row.keys() != fields.keys():
            raise ValueError("Check row fields.")
        for key, kind in fields.items():
            value = row[key]
            if kind == "integer":
                if type(value) is not int:
                    raise ValueError("Expected an integer.")
            elif (
                type(value) is not str
                or not value.strip()
                or len(value) > 1600
                or SENSITIVE.search(value)
            ):
                raise ValueError("Expected short non-sensitive text.")
            elif isinstance(kind, list) and value not in kind:
                raise ValueError("Unknown choice.")


def changes(draft, patch):
    validate(draft, DRAFT)
    validate(patch, CHANGE)
    previous = 0
    out = []
    for v in patch:
        i = v["index"]
        if not previous < i <= len(draft):
            raise ValueError("Check index range, duplicates and original order.")
        previous = i
        row = draft[i - 1]
        quote = v["quote"]
        hits = [
            (key, row[key].find(quote))
            for key in ("cause", "explains")
            if quote in row[key]
        ]
        if len(quote.strip()) < 2 or len(hits) != 1:
            raise ValueError("Quote a unique phrase from cause or explains.")
        key, offset = hits[0]
        if row[key].find(quote, offset + 1) != -1:
            raise ValueError("Quote a longer unique phrase.")
        out.append([i, key, offset, len(quote), v["action"]])
    return out


def record(folder, arm, name, args):
    if arm not in REVIEW or name not in ("draft", "revisions"):
        raise ValueError("Unknown handoff.")
    now = time.time()
    elapsed = now - float((folder / "opened").read_text())
    if (folder / "end").exists() or not 0 <= elapsed <= 720:
        raise ValueError("Closed session.")
    if type(args) is not dict or args.keys() != {"items"}:
        raise ValueError("Provide items.")
    d = folder / "draft.json"
    path = folder / (name + ".json")
    if path.exists():
        raise ValueError("Already recorded.")
    if name == "draft":
        validate(args["items"], DRAFT)
        message = REVIEW[arm]
    else:
        if not d.is_file():
            raise ValueError("Submit draft first.")
        draft = json.loads(d.read_text(encoding="utf8"))
        changes(draft["items"], args["items"])
        message = FINISH
    with path.open("x", encoding="utf8", newline="\n") as sink:
        json.dump({"time": now, "items": args["items"]}, sink, ensure_ascii=False)
    return message
