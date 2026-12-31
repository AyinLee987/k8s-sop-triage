"""R417. Export the verified phase comparison to a self-contained interactive page."""

from pathlib import Path

from scripts import handoff_phase_result as result

DOC = result.DOC.with_name("HANDOFF_PHASE.html")
TEMPLATE = Path(__file__).with_suffix(".html")


def project(packet):
    return {
        n: [{key: r[key] for key in ("events", "groups", "close")} for r in s["rows"]]
        for n, s in packet["scores"].items()
    }


def embed(template, data):
    if template.count("__DATA__") != 1:
        raise ValueError("expected exactly one data slot")
    return template.replace("__DATA__", result.h.encode(data).replace("<", r"\u003c"))


def render():
    return embed(TEMPLATE.read_text(encoding="utf8"), project(result.verified()))


if __name__ == "__main__":
    DOC.write_text(render(), encoding="utf8", newline="\n")
