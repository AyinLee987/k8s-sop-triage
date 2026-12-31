"""Replay the R370 interruption. Do not manufacture grades for an invalid comparison."""

from pathlib import Path

from scripts import receipt_result as result

h, need = result.h, result.need
TEMPLATE = Path(__file__).with_name("receipt_trace.html")
PAGE = result.DOC.with_name("RECEIPT_TRACE.html")
TOKEN = "<!--DATA-->"


def combine(stopped):
    out = {}
    for case, data in result.verify(stopped)["cases"].items():
        out[case] = {}
        for name, item in data["arms"].items():
            signals = stopped["signals"][name]
            out[case][name] = {
                **{k: item[k] for k in ("steps", "elapsed", "submitted", "checkpoint")},
                "reported": [t for t, _ in signals["approval_messages"]],
                "blocked_at": signals["blocked_at"],
            }
    return out


def render():
    template = TEMPLATE.read_text(encoding="utf8")
    need(template.count(TOKEN) == 1)
    data = combine(result.verified())
    return template.replace(TOKEN, h.encode(data).replace("<", r"\u003c"))


if __name__ == "__main__":
    PAGE.write_text(render(), encoding="utf8", newline="\n")
