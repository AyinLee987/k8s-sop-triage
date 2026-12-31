"""R405. Publish the exact materials for completed stages without free text."""

from pathlib import Path

from scripts import ticket_first_result as result

h, need, t = result.h, result.need, result.t


def project(labels, pages, first, traces=None, second=None, audit=None):
    need(labels.keys() == pages.keys())
    need(first.keys() == {k for k, p in pages.items() if p["eligible"]})
    if traces is not None:
        need(traces.keys() == {k for k, p in first.items() if p})
    if second is not None:
        need(
            traces is not None
            and second.keys() == {k for k, p in traces.items() if p["eligible"]}
        )
        need(all(set(v) == set("ABDM") for v in second.values()))
    if audit is not None:
        need(
            second is not None
            and audit.keys() == {k for k, p in second.items() if p["A"]}
        )
        need(all(set(v) == set("JP") for v in audit.values()))

    def only(x, cols=("service", "dispatch")):
        return {f: x[f] for f in cols} if x is not None else None

    return {
        "labels": labels,
        "pages": {k: only(x, ("samples", "metrics")) for k, x in pages.items()},
        "first": {k: only(x) for k, x in first.items()},
        "traces": None
        if traces is None
        else {k: only(x, ("trace", "spans", "eligible")) for k, x in traces.items()},
        "second": None
        if second is None
        else {k: {a: only(row[a]) for a in "ABDM"} for k, row in second.items()},
        "audit": None
        if audit is None
        else {
            k: {
                "P": only(row["P"], ("service",)),
                "J": only(row["J"], ("service", "wrong")),
            }
            for k, row in audit.items()
        },
    }


def render(traces=None, second=None, audit=None):
    data = project(
        result.verified()["labels"],
        t.prefix.verified()["pages"],
        result.run.verified()[0],
        traces,
        second,
        audit,
    )
    encoded = h.encode(data)
    page = (
        Path(__file__).with_name("ticket_follow_view.html").read_text(encoding="utf8")
    )
    need("<" not in encoded and page.count("__DATA__") == 1)
    return page.replace("__DATA__", encoded)


if __name__ == "__main__":
    t.DOC.with_suffix(".html").write_text(render(), encoding="utf8", newline="\n")
