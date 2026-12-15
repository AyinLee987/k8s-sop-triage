"""Local punctuation suggestions for otherwise unreadable v4 reports.

Never imported by the pilot, batch, action loop, grading, packet or model workers.
No prose is generated and no candidate is passed back to those readers.
"""

from __future__ import annotations

import json
import re
from hashlib import sha256

from triage.holmes_io import diagnosis_block, json_fence, parse_object
from triage.trajectory import MECHANISMS

_CLOSERS = ("</｜｜DSML｜｜ parameter>", "</｜｜DSML｜｜ invoke>", "</｜｜DSML｜｜ calls>")
# A literal phrase surrounded by Chinese prose. Exclude JSON separators,
# escapes, embedded keys, punctuation and all control characters.
_PHRASE = re.compile(
    r'(?<=[\u4e00-\u9fff])"[a-zA-Z0-9\u4e00-\u9fff][ A-Za-z0-9\u4e00-\u9fff./_-]{0,127}"(?=[\u4e00-\u9fff])'
)
_JOINER = re.compile(
    r"和|与|跟|同|及|并|且|和或|以及|及其|并且|而且|同时|还有|再?加上|"
    r"[又抑亦]?或者?是?|还是|否则|二选一|而是|而非|用?斜[线杠]|"
    r"and|or|nor|xor|andor|orand|orelse|andalso|plus|versus|vs|aswellas|either|both"
)
_TOP = {"root_causes", "not_causes", "unexplained", "explanation"}


def _ambiguous(phrase):
    # Two independent strings joined by a connective would also parse after
    # escaping both quotes. Do not collapse their boundary into a literal.
    parts = phrase.lower().split("/")
    if len(parts) > 1 and sum(len(p.split()) <= 1 for p in parts) > 1:
        return True  # at least two bare alternatives
    for part in parts:
        words = re.split(r"[ ._-]+", part.strip())
        compact = "".join(words)
        if len(compact) < 2 or _JOINER.fullmatch(compact) or any(_JOINER.fullmatch(w) for w in words):
            return True
    return False


def _text(value):
    return isinstance(value, str) and bool(value.strip())


def _prose(value):
    return type(value) is list and all(_text(x) for x in value)


def _row(value, names):
    return type(value) is dict and set(value) == set(names.split()) and all(_text(x) for x in value.values())


def _cause(item):
    if not isinstance(item, dict) or set(item) != {
        "object",
        "role",
        "mechanism",
        "cause",
        "confidence",
        "evidence",
        "explains",
        "alternatives",
    }:
        return False
    if not all(_text(item[k]) for k in ("object", "cause", "mechanism", "role", "confidence", "explains")):
        return False
    return (
        item["mechanism"] in MECHANISMS
        and item["role"] in ("primary", "secondary")
        and item["confidence"] in ("low", "medium", "high")
        and _prose(item["evidence"])
        and type(item["alternatives"]) is list
        and all(
            _row(x, "mechanism why_not_ruled_out would_separate") and x["mechanism"] in MECHANISMS
            for x in item["alternatives"]
        )
    )


def _v4(block):
    return (
        set(block) == _TOP
        and type(block["root_causes"]) is list
        and all(_cause(x) for x in block["root_causes"])
        and type(block["not_causes"]) is list
        and all(_row(x, "object why") for x in block["not_causes"])
        and _prose(block["unexplained"])
        and _text(block["explanation"])
    )


def _patch(original):
    current = original
    edits = []
    # At most four pairs of embedded quotes or one misplaced outer brace.
    for _ in range(5):
        try:
            parsed = parse_object(current)
        except json.JSONDecodeError as exc:
            if exc.msg == "Expecting ',' delimiter" and len(edits) < 8:
                start = exc.pos - 1
                pair = _PHRASE.match(current, start)
                if not pair or start < 1 or _ambiguous(pair[0][1:-1]):
                    return None
                stop = pair.end() - 1
                left = start - len(edits)
                right = stop - len(edits)
                if edits and left <= edits[-1]["offset"]:
                    return None
                for position in (left, right):
                    edits.append({"offset": position, "old": '"', "new": '\\"'})
                current = current[:start] + "\\" + current[start:stop] + "\\" + current[stop:]
            elif exc.msg == "Extra data" and not edits:
                prefix = current[: exc.pos].rstrip()
                suffix = current[exc.pos :]
                if not prefix.endswith("}") or not suffix.startswith('"explanation"'):
                    return None
                previous = parse_object(prefix)
                final = parse_object("{" + suffix + "}")
                if set(previous) != _TOP - {"explanation"} or not _row(final, "explanation"):
                    return None
                cut = len(prefix) - 1
                current = current[:cut] + "," + current[cut + 1 :] + "}"
                # A splice must preserve every decoded value from both original fragments.
                if parse_object(current) != {**previous, **final}:
                    return None
                edits = [
                    {"offset": cut, "old": "}", "new": ","},
                    {"offset": len(original), "old": "", "new": "}"},
                ]
            else:
                return None
        else:
            if not edits or not _v4(parsed):
                return None
            return current, edits
    return None


def _alternative_splits(fixed, changes):
    """Can a phrase connect two distinct entries in an equally valid v4 list?

    Use the parser and schema, independent of the language or connector. Each
    pair is tested separately after the other punctuation edits are held fixed.
    Offsets in changes refer to the original body before the added backslashes.
    """
    if changes[0]["old"] != '"':
        return []
    ambiguous = []
    for i in range(0, len(changes), 2):
        start = changes[i]["offset"] + i
        stop = changes[i + 1]["offset"] + i + 1
        split = fixed[:start] + '","' + fixed[stop + 2 :]
        try:
            alternative = parse_object(split)
        except ValueError:
            continue
        if _v4(alternative):
            ambiguous.append(i // 2 + 1)
    return ambiguous


def suggest(text):
    """Only a reversible punctuation diff and counts leave this function, never free text."""
    if not isinstance(text, str) or len(text) > 131072:
        return None
    try:
        # The known protocol trailer sometimes touches the closing fence.
        # Ignore it only for locating a draft, never for the decision reader.
        at = text.rfind(_CLOSERS[0])
        markers = at >= 0 and tuple(text[at:].strip().splitlines()) == _CLOSERS
        answer = text[:at] if markers else text
        span = json_fence(answer)
        if not span or not span.multiline or span.blocks != 1 or answer[span.end :].strip():
            return None
        if diagnosis_block(answer)[1] != "malformed":
            return None
        body = text[span.body_start : span.body_end]
        result = _patch(body)
        if not result:
            return None
        fixed, changes = result
        splits = _alternative_splits(fixed, changes)
        if splits and 2 * len(splits) == len(changes):
            return None  # no independent punctuation error supports the escape hypothesis
        block, status = diagnosis_block(fixed)
        if status != "complete":
            return None
        # All offsets are in the unmodified answer, measured in Unicode code points.
        restored = fixed
        delta = len(fixed) - len(body)
        for edit in reversed(changes):
            delta -= len(edit["new"]) - len(edit["old"])
            at = edit["offset"] + delta
            restored = restored[:at] + edit["old"] + restored[at + len(edit["new"]) :]
            offset = edit["offset"] + span.body_start
            edit.update(
                offset=offset, line=text.count("\n", 0, offset) + 1, column=offset - text.rfind("\n", 0, offset)
            )
        if restored != body or delta:
            return None
        return {
            "kind": "embedded_quotes" if changes[0]["old"] == '"' else "early_close",
            "alternative_splits": splits,
            "answer_sha256": sha256(text.encode()).hexdigest(),
            "body_sha256": sha256(fixed.encode()).hexdigest(),
            "body_start": span.body_start,
            "body_end": span.body_end,
            "trailing_markers": markers,
            "changes": changes,
            "counts": {k: len(block[k]) for k in ("root_causes", "not_causes", "unexplained")},
        }
    except (ValueError, RecursionError):
        return None


def diagnostic(record, trace):
    if record.get("finish_reason") != "stop" or trace.get("state") != "abstain":
        return None
    reasons = {f["code"] for f in trace["findings"] if f["action"] == "abstain"}
    if reasons != {"malformed_report"}:
        return None
    return suggest(record.get("result", record.get("analysis")))


def markdown(note):
    counts = note["counts"]
    lines = [
        "## 报告格式核对",
        "",
        "建议仅涉及标点。以下位置均从原始回答的第 1 行、第 1 列起算，按 Unicode 字符计。",
        "",
    ]
    if note.get("alternative_splits"):
        pairs = "、".join(str(pair) for pair in note["alternative_splits"])
        lines += [
            (
                f"**需人工区分**　按下列引号从前到后配对，第 {pairs} 对也可以分出两条独立记录。"
                "以下仅展示统一转义的假设，另一种分项方式也符合格式。请核对原意后再判断条数。"
            ),
            "",
        ]
    for change in note["changes"]:
        action = {
            '"': "在正文双引号前添加转义符",
            "}": "将提前闭合的右花括号换成逗号",
            "": "在解释字段之后补回右花括号",
        }[change["old"]]
        lines.append(f"- 第 {change['line']} 行第 {change['column']} 列，{action}。")
    lines += [
        "",
        f"按建议检查后可读出 {counts['root_causes']} 条根因、{counts['not_causes']} 条排除项和 {counts['unexplained']} 条未解释现象。",
    ]
    if note["trailing_markers"]:
        lines += ["代码块后还有工具协议标记。这一部分原样保留，不视为最终决定。"]
    lines += ["这些数字仅说明结构可读。原记录继续弃权，不用于执行、模型复核或自动改判。", ""]
    return "\n".join(lines)
