"""Conservative text probes for stated checkout medians. No schedule or target input."""

from __future__ import annotations

import re
from decimal import Decimal
from statistics import median

from scripts import checkout_receiver_arithmetic as legacy

require = legacy.require
RAW = Decimal("0.005")
LABEL = r"(?:中位数|中位值|中位耗时|中位|中值|P50)"
WHOLE = r"(?:(?:下单|订单)?(?:全程|总耗时|端到端)(?:耗时)?)"
REL = r"(?:比|较)\s*(?P<other>[甲乙])路?\s*(?P<sign>更?高出?|更?低|更?多出?|更?少|更?长|更?短|更?慢|更?快)"
METRIC = rf"(?:{WHOLE}\s*的?\s*{LABEL}|{LABEL}\s*{WHOLE})"
VALUE = r"\s*(?:为|是|达|[=：:])?\s*(?P<about>约为?|大约|大概|接近|将近|近|≈|~)?\s*"
NUMBER = r"(?P<number>\d+(?:\.\d+)?)\s*(?:毫秒|ms)(?![a-zA-Z])"
SINGLE = re.compile(
    rf"(?:(?P<side>[甲乙])路?\s*(?:的)?)?\s*{METRIC}\s*(?:{REL})?{VALUE}{NUMBER}",
    re.IGNORECASE,
)
PAIR = re.compile(
    rf"(?P<sides>[甲乙](?:路)?(?:和|与|、|及|/|，)?[甲乙]路?)\s*(?:的)?{METRIC}\s*分别{VALUE}(?P<a>\d+(?:\.\d+)?)\s*(?:毫秒|ms)?\s*(?:和|与|、|及|/|，)\s*(?P<b>\d+(?:\.\d+)?)\s*(?:毫秒|ms)(?![a-zA-Z])",
    re.IGNORECASE,
)
MENTION = re.compile(LABEL, re.IGNORECASE)
UNCERTAIN = re.compile(
    r"左右|上下|以内|以上|以下|以[前后]|不到|不超过|至少|至多|约|大概|将近|接近|不高于|高于|可能|近似|预计|预期|假设|大于|低于|小于|实际为|有误|原稿|疑似|至\d|[~≈～<>≤≥±—–]|\d\s*[-到]\s*\d"
)


def inputs(info):
    """Do not import the actual (unrounded) RPC duration from the replay."""
    checked = legacy.stats(info)
    arrays = {}
    for side, line in zip("甲乙", info.splitlines()[-2:], strict=True):
        raw = line.split("全程 ", 1)[1].split("。", 1)[0]
        arrays[side] = [Decimal(v) for v in raw.split("、")]
    require([median(v) for v in arrays.values()] == checked["medians"])
    return arrays


def scope(text, match):
    """Resolve implicit subjects only in a marked route paragraph or a single named clause."""
    start = match.start()
    end = match.end()
    left = max((text.rfind(c, 0, start) for c in "\n。；，！？"), default=-1) + 1
    right = re.search(r"[\n。；，！？]", text[end:])
    before = text[left:start]
    clause = text[left : end + (right.start() if right else len(text) - end)]
    if UNCERTAIN.search(clause):
        return None
    if re.search(
        "加购|探针|存活|检查|服务内|支付通过前|支付前|日志差|另一路|两路|双方", before
    ):
        return None
    side = match.groupdict().get("side")
    if side:
        if re.search(r"[甲乙]路?\s*(?:和|与|、|及|/)?\s*$", before):
            return None
        return side
    subjects = set(re.findall("[甲乙]", before))
    if len(subjects) == 1:
        return next(iter(subjects))
    if subjects:
        return None
    line = text[text.rfind("\n", 0, start) + 1 : start]
    bracket = re.match(r"^\s*([甲乙])路?\s*[：:｜|]", line)
    return bracket[1] if bracket else None


def findings(text):
    found = []
    covered = set()
    for regex in [PAIR, SINGLE]:
        for m in regex.finditer(text):
            labels = {t.start() for t in MENTION.finditer(text, m.start(), m.end())}
            if covered & labels:
                continue
            covered.update(labels)
            if regex is PAIR:
                a, b = re.findall("[甲乙]", m["sides"])
                if (
                    a == b
                    or UNCERTAIN.search(m[0])
                    or re.match(
                        r"^\s*(?:左右|上下|以上|以下|以内|[～~±])", text[m.end() :]
                    )
                ):
                    continue
                candidates = [(a, "a"), (b, "b")]
            else:
                side = scope(text, m)
                if side is None or side == m["other"]:
                    continue
                if m["other"]:
                    higher = not m["sign"].endswith(("低", "少", "短", "快"))
                    side = side + m["other"] if higher else m["other"] + side
                candidates = [(side, "number")]
            for subject, group in candidates:
                found.append(
                    {
                        "at": m.start(group),
                        "value": m[group],
                        "subject": subject,
                        "phrase": m[0].strip(),
                        "offset": m.start() + len(m[0]) - len(m[0].lstrip()),
                    }
                )
    return sorted(found, key=lambda a: a["at"])


def half_digit(value):
    return Decimal(1).scaleb(value.as_tuple().exponent) / 2


def calculate(arrays, subject):
    if subject in ("甲", "乙"):
        return median(arrays[subject])
    require(subject in ("甲乙", "乙甲"))
    return median(arrays[subject[0]]) - median(arrays[subject[1]])


def check(arrays, claims):
    """Predeclared bound includes cent rounding of both intermediate medians."""
    result = []
    for claim in claims:
        c = claim["subject"]
        true = calculate(arrays, c)
        value = Decimal(claim["value"])
        require(value.is_finite() and value >= 0)
        allowance = half_digit(value) + (RAW if len(c) == 1 else 4 * RAW)
        literal = any(value in arrays[lane] for lane in c)
        flag = abs(true - value) > allowance
        prior = []
        if len(c) == 2 and flag:
            for old in result:
                key = old["subject"]
                if old["flag"] and len(key) == 1:
                    replacement = Decimal(old["value"])
                    alternative = calculate({**arrays, key: [replacement] * 12}, c)
                    if abs(alternative - value) <= allowance + half_digit(replacement):
                        prior.append(old["at"])
        result.append(
            {
                **claim,
                "expected": str(true),
                "allowance": str(allowance),
                "literal": literal,
                "flag": flag,
                "consistent_with": prior,
            }
        )
    return result


def inspect(info, text):
    rows = check(inputs(info), findings(text))
    return {
        "labels": len(MENTION.findall(text)),
        "claims": rows,
        "first": next((r["at"] for r in rows if r["flag"]), None),
    }


def development():
    old = legacy.score
    data = old.h.get(old.FILE)
    source = old.hand.source(old.hand.obs.timing.read(old.hand.obs.FILE))
    drafts = old.hand.prefix(source, data["records"], "drafts")
    require(old.h.digest(drafts) == data["votes"]["drafts"]["prefix"])
    return {k: inspect(v["data"], v["text"]) for k, v in drafts["items"].items()}


if __name__ == "__main__":
    print(legacy.h.encode(development()))
