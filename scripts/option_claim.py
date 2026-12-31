"""R330. Match explicit claims that a service is missing from the output options."""

import re

_SCOPE = (
    r"(?:(?:输出|回包|返回|响应|填报)(?:格式|字段)?(?:的)?(?:服务)?"
    r"(?:枚举(?:值)?|选项|可选项|候选(?:列表|清单|表))|"
    r"(?:输出|回包|返回|响应)格式|(?:服务)?枚举(?:值)?|"
    r"(?:可选|允许的)服务(?:列表|清单)?|选项(?:列表)?|候选项|(?:JSON\s*)?schema)"
)
_LOCATION = r"\s*(?:里面|之中|中|内|里)?\s*"
_ABSENT = (
    r"(?:缺少|缺失|缺了|没有(?:提供|列出|包含|给出)?|没(?:有|给|列出)|"
    r"不(?:包含|包括|含)|未(?:包含|提供|列出|给出|列入|涵盖)|无(?!法))"
)
_CLAIM = re.compile(
    rf"(?:{_SCOPE}{_LOCATION}{_ABSENT}(?:了)?|(?P<reverse>不在|未列入){_LOCATION}{_SCOPE}{_LOCATION})",
    re.IGNORECASE,
)
_NEGATED = re.compile(
    r"(?:并非|并不是|不是|不应说|没有说|并未|不缺|误称|误以为|并无|否认|不认为)\s*$"
)
_OBSERVATION = re.compile(
    r"^\s*(?:任何|相关|对应)?\s*(?:追踪|链路|样本|数据|观测|指标|日志|trace|缺少|缺失)",
    re.IGNORECASE,
)
_UNSAFE = re.compile(
    r"如果|假如|假设|若|可能|疑似|似乎|是否|也许|不确定|[?？]|还是|或|"
    r"并非|不是|误以为|误称|不缺|其实|实则|实际有|更正|说法有误|并未|"
    r"并列|备选之一|别名|示例|并行核查|非首选|不选|不建议|不认为|不能断言|"
    r"无法确认|未确认|原文|声称|并不|否认|并没有|也缺|均不在"
)
_TOKEN = re.compile(r"[A-Za-z0-9_-]+")
_NAME = r"""[\s:：=]*[「『“‘"'`]?(?P<name>[A-Za-z0-9_-]+)[」』”’"'`]?"""
_DIRECT = re.compile(
    rf"(?:\s*服务(?:名)?)?{_NAME}(?:\s*(?:这|这一|该)?(?:服务|选项|项))?\s*$"
)
_PREFERRED = re.compile(
    rf"首选(?:服务)?(?:派给|应派给|应为|是|为)?{_NAME}\s*(?=[，,]|$)"
)
_FALLBACK = re.compile(
    r"[,，]\s*(?:(?:故|因此|所以|只能|只好|被迫|暂缓|暂时)\s*){0,3}"
    rf"(?:改填|改选|改用|改派给|填次选|次选(?:为|是)?|退而求其次(?:选|填)?){_NAME}\s*(?=[，,]|$)"
)
_PREVIOUS = re.compile(r"\s*(?:该|此|这个|这一)(?:服务|选项|项)\s*$")
_SENTENCE = re.compile(r"[^。！？!?；;\n]+[！？!?]?")


def _claims(text):
    for sentence in _SENTENCE.finditer(text):
        s = sentence.group()
        for match in _CLAIM.finditer(s):
            left = s[: match.start()]
            right = s[match.end() :]
            if _NEGATED.search(left) or _OBSERVATION.match(right):
                continue
            yield sentence.start(), s, match


def _target(sentence, match, chosen):
    left = sentence[: match.start()]
    tail = sentence[match.end() :]
    right = tail.split("，", 1)[0].split(",", 1)[0]
    reverse = match["reverse"]
    preferred = list(_PREFERRED.finditer(left))
    fallback = list(_FALLBACK.finditer(tail))
    if fallback and (len(fallback) != 1 or fallback[0]["name"] != chosen):
        return None, 0
    if len(preferred) == 1:
        first = preferred[0]
        if reverse and (first.end() == len(left) or _PREVIOUS.search(left)):
            return first, 0
        if not reverse and _PREVIOUS.fullmatch(right):
            return first, 0
    # An absent name alone says nothing about which service was preferred.
    if fallback and "首选" not in left:
        if reverse:
            return _DIRECT.search(left), 0
        return _DIRECT.fullmatch(right), match.end()
    return None, 0


def detect(
    evidence: str, chosen: str, candidates: list[str], allowed: list[str]
) -> dict:
    """Return the exact source span, or abstain. No truth, dispatch or trace input."""
    claims = list(_claims(evidence))
    result = {"mention": bool(claims), "service": None, "start": None, "end": None}
    if len(claims) != 1:
        return result
    pool = set(candidates)
    if (
        pool != set(allowed)
        or len(pool) != len(candidates)
        or len(pool) != len(allowed)
        or chosen not in pool
    ):
        return result
    offset, sentence, match = claims[0]
    if _UNSAFE.search(sentence):
        return result
    target, start = _target(sentence, match, chosen)
    if not target:
        return result
    name = target["name"]
    if name == chosen or name not in pool:
        return result
    tokens = [m for m in _TOKEN.finditer(evidence) if m.group() == name]
    if len(tokens) != 1:
        return result
    begin = offset + start + target.start("name")
    end = begin + len(name)
    if tokens[0].span() != (begin, end) or evidence[max(0, begin - 1) : begin] in (
        "/",
        ".",
    ):
        return result
    # Another listed service before the claim can change the antecedent.
    # After the claim allow only the structured fallback, not a third name.
    if any(
        m.group() in pool
        and offset + m.start() != begin
        and (m.start() < match.end() or m.group() != chosen)
        for m in _TOKEN.finditer(sentence)
    ):
        return result
    return {"mention": True, "service": name, "start": begin, "end": end}
