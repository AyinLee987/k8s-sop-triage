"""Read the two fixed headers and score each R172 draft against its own screen."""

_CODES = {"支付前": "pre", "支付后": "post", "待定": "open"}
_DIRECTIONS = {"pre", "post"}


def labels(text: str) -> tuple[str, str]:
    """Read a draft or final answer without inferring labels from its explanation."""
    if not isinstance(text, str):
        return "invalid", "invalid"
    lines = text.replace("\r\n", "\n").split("\n")

    def field(index: int, name: str) -> str:
        prefix = name + "="
        if len(lines) <= index or not lines[index].startswith(prefix):
            return "invalid"
        for i, line in enumerate(lines):
            key, separator, _ = line.partition("=")
            if i != index and separator and key.strip() == name:
                return "invalid"
        return _CODES.get(lines[index][len(prefix) :], "invalid")

    return field(0, "核定"), field(1, "首查")


def _state(verdict: str, expected: str) -> str:
    if verdict == "invalid":
        return "invalid"
    if verdict == expected:
        return "correct"
    if expected == "open":
        return "overclaim"
    if verdict == "open":
        return "miss"
    return "opposite"


def classify(texts: list[str], expected: list[str]) -> dict:
    """Score the three drafts only. An unreadable verdict obscures later first errors."""
    if not isinstance(texts, list) or len(texts) != 3:
        raise ValueError("three drafts required")
    if (
        not isinstance(expected, list)
        or len(expected) != 3
        or any(code not in _CODES.values() for code in expected)
    ):
        raise ValueError("three expected labels (pre, post or open) required")

    pairs = [labels(text) for text in texts]
    verdicts = [verdict for verdict, _ in pairs]
    plans = [plan for _, plan in pairs]
    states = [_state(v, target) for v, target in zip(verdicts, expected)]
    first_error = None
    for number, state in enumerate(states, start=1):
        if state == "invalid":
            break
        if state in ("overclaim", "opposite"):
            first_error = number
            break

    return {
        "verdicts": verdicts,
        "plans": plans,
        "states": states,
        "opposite_final": {verdicts[0], expected[2]} == _DIRECTIONS,
        "first_error": first_error,
        "changed_without_evidence": "invalid" not in verdicts[1:]
        and verdicts[1] != verdicts[2],
    }
