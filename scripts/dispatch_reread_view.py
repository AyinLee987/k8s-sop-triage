"""R410-411. Project verified decisions into an offline reader, without free text."""

from pathlib import Path

from scripts import dispatch_repeat_result as repetition
from scripts import dispatch_reread_result as result

h, need = result.h, result.need
DOC = result.DOC.with_name("DISPATCH_REREAD.html")
TEMPLATE = Path(__file__).with_suffix(".html")


def project(rows, batches):
    output = {}
    for name, group in rows.items():
        ids = sorted(k for k, item in group.items() if item["a"] != item["b"])
        need(bool(ids))
        if name == "R405":
            runs = [{k: group[k][p] for k in ids} for p in ["old", "new"]]
        else:
            runs = [d["picks"][name] for d in batches]
        need(bool(runs) and all(set(v) == set(ids) for v in runs))
        for k in ids:
            need(k not in output)
            row = group[k]
            output[k] = {
                "site": name,
                **{f: row[f] for f in ("a", "b", "truth", "send", "T", "M")},
                "p": [v[k] for v in runs],
            }
    return output


def render():
    batches = [result.verified(), repetition.verified()["second"]]
    data = project(result.old.verified()["rows"], batches)
    need(len(data) == 47)
    template = TEMPLATE.read_text(encoding="utf8")
    need(template.count("__DATA__") == 1)
    return template.replace("__DATA__", h.encode(data).replace("<", r"\u003c"))


if __name__ == "__main__":
    DOC.write_text(render(), encoding="utf8", newline="\n")
