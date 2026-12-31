"""R403. Render only completed windows and structured registrations, never notes."""

from pathlib import Path

from scripts import handoff_first_result as start

need, h, t = start.need, start.h, start.run.t


def selected(reply, fields):
    if reply is None:
        return None
    return {f: reply[f] for f in fields}


def project(labels, pages, first, second=None, audit=None):
    fields = ("service", "dispatch")
    need(labels.keys() == pages.keys() == first.keys())
    if second is not None:
        need(second.keys() == {k for k, v in first.items() if v is not None})
        need(all(set(row) == set("ABD") for row in second.values()))
    if audit is not None:
        need(
            second is not None
            and audit.keys() == {k for k, v in second.items() if v["A"] is not None}
        )
        need(all(set(row) == set("JP") for row in audit.values()))

    def periods(k):
        yield "60"
        if second is not None and k in second:
            yield "180"
        if audit is not None and k in audit:
            yield "600"

    return {
        "labels": labels,
        "pages": {
            k: {w: windows[w] for w in periods(k)} for k, windows in pages.items()
        },
        "first": {k: selected(v, fields) for k, v in first.items()},
        "second": None
        if second is None
        else {
            k: {a: selected(x, fields) for a, x in row.items()}
            for k, row in second.items()
        },
        "audit": None
        if audit is None
        else {
            k: {
                "J": selected(row["J"], ("service", "wrong")),
                "P": selected(row["P"], ("service",)),
            }
            for k, row in audit.items()
        },
    }


def render(second=None, audit=None):
    first, _ = start.run.verified()
    labels = start.previous.verified()["labels"]
    pages = t.windows.verified()["pages"]
    packet = project(labels, pages, first, second, audit)
    encoded = h.encode(packet)
    need("<" not in encoded)
    template = (
        Path(__file__).with_name("handoff_review_view.html").read_text(encoding="utf8")
    )
    need(template.count("__DATA__") == 1)
    return template.replace("__DATA__", encoded)


if __name__ == "__main__":
    start.verified()
    t.DOC.with_suffix(".html").write_text(render(), encoding="utf8", newline="\n")
