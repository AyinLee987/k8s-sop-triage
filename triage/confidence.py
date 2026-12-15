"""What does a high-confidence diagnosis still leave open? Only emit check labels."""

from __future__ import annotations

import re

# These are affirmative statements of ambiguity in the author's current evidence.
# The observation proposed for a future test is deliberately not a source.
_AMBIGUITY = re.compile(
    r"无法区分|分不清|无法确定(?:是|哪|具体|究竟)|(?:看不出|不知道|无法辨认)(?:是)?(?:哪一端|哪一侧|哪一头)"
    r"|(?:观测|预测|现象|表现|往返时间|耗时|症状|观测数据)[^，,。；;\n]{0,28}"
    r"(?:不可分(?:辨)?(?!割)|(?:完全)?等价|一模一样|完全相同|预测相同)"
    r"|预测(?:的现象)?相同"
)
_CONDITIONAL = re.compile(
    r"并非|不能说|不能断定|不代表|不等于|未必|并不|不是|不再|"
    r"(?:如果|假如|假设|若|一旦|即便|即使|除非)|[?？]|"
    r"不(?:是|完全|再|能认为|会|一定|可能)?(?:完全)?(?:相同|等价|一模一样|无法区分)|"
    r"从未|并未|未能证明|是否|从前|之前|此前|当初|曾经|后来|现已|现在已|已(?:经)?(?:能|排除|证实|区分)|但(?:是)?(?:现在|目前)"
)


def _explicit(text):
    if not isinstance(text, str):
        return False
    # Treat a qualification as reason to abstain from interpreting this alternative.
    return _AMBIGUITY.search(text) is not None and _CONDITIONAL.search(text) is None


def check(item, mechanisms):
    """Classify the scope of the unresolved part. Never modify the declared confidence."""
    if item.get("confidence") != "high":
        return None
    options = item.get("alternatives")
    if isinstance(options, str):
        options = [options]
    if not isinstance(options, list):
        return None
    primary = item.get("mechanism")
    unresolved = set()
    for alt in options:
        if isinstance(alt, dict):
            why = alt.get("why_not_ruled_out")
            mechanism = alt.get("mechanism")
        else:
            why, mechanism = alt, None
        if _explicit(why):
            unresolved.add(mechanism if isinstance(mechanism, str) and mechanism in mechanisms else "unknown")
    if not unresolved:
        return None
    if primary == "unknown":
        return "confidence_scope"
    if isinstance(primary, str) and primary in mechanisms:
        if unresolved - {primary, "unknown"}:
            return "mechanism_overlap"
        if unresolved == {primary}:
            return "mechanism_detail"
    # Older free-form diagnoses need a manual check, without guessing which part is uncertain.
    return "confidence_conflict"
