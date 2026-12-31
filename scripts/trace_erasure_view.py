"""Render preselected observations and replayed decisions. No private text needed."""

from pathlib import Path

from scripts import trace_erasure_result as r

DOC = r.DOC.with_name("TRACE_ERASURE.html")
TEMPLATE = Path(__file__).with_suffix(".html")


def project(key, windows, record, observed, answers):
    target = record["targets"]["duo"]
    r.need(
        target
        and target != record["first"]
        and record["dispatch"] == "send"
        and record["supported"]
    )
    r.need(len(observed) == 20 and windows["F"] == list(range(1, 21)))
    r.need(set(answers) in (set(r.t.ARMS), set(r.t.ARMS + r.t.DETAIL)))
    r.need([x["id"] for x in record["counts"]] == windows["P"])
    r.need(key.startswith("q") and len(key) == 4)
    return {
        "label": record["label"],
        "first": record["first"],
        "target": target,
        "trace": observed,
        "keep": windows,
        "answers": answers,
        "support": record["counts"],
    }


def payload():
    plan = r.t.verified()
    records = r.t.prev.verified()["records"]
    pages = r.t.s.inputs()
    main, detail = r.verified()
    out = {}
    for k, windows in plan["groups"].items():
        answers = main["choices"][k].copy()
        if detail and k in detail["choices"]:
            answers.update(detail["choices"][k])
        out[k] = project(k, windows, records[k], pages[k]["trace"], answers)
    return out


def render():
    text = TEMPLATE.read_text(encoding="utf8")
    data = r.h.encode(payload())
    r.need("<" not in data and text.count("__DATA__") == 1)
    return text.replace("__DATA__", data)


if __name__ == "__main__":
    DOC.write_text(render(), encoding="utf8", newline="\n")
