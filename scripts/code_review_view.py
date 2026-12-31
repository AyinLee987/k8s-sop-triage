"""R406. Render the closed first-choice ledger as a standalone review board."""

from pathlib import Path

from scripts import code_review_result as result
from scripts.queue_policy import _baro

DOC = result.DOC.with_name("CODE_REVIEW.html")
TEMPLATE = Path(__file__).with_suffix(".html")


def evidence(page):
    metrics = page["metrics"]
    leader, gap = _baro([{"name": m, "score": v} for m, v in metrics])
    runner = next(
        (m for m in metrics[1:] if m[0].split("_")[0].replace("-db", "") != leader),
        None,
    )
    trace = None
    if page["trace"]:
        src, operation, *windows = page["trace"][0][:4]
        trace = [src, operation, *([w[0], w[2]] if w else None for w in windows)]
    return {
        "metrics": metrics[:1] + ([runner] if runner else []),
        "gap": float(gap),
        "trace": trace,
        "emitter": page["emitter"],
        "duplicate": page.get("duplicate"),
    }


def project(report, replies, data):
    score = report["score"]
    queue = score["hold"]
    rows = {}
    for k, page in sorted(data["pages"].items()):
        reply = replies.get(k) or {}
        rows[k] = {
            **evidence(page),
            "service": reply.get("service"),
            "dispatch": reply.get("dispatch"),
            "eligible": page["eligible"],
            "target": report["labels"][k]["service"],
            "outside": k in score["outside"],
        }
    fields = (
        "selected",
        "caught",
        "missed",
        "false_positive",
        "gain",
        "loss",
        "still_wrong",
    )
    return {
        "rows": rows,
        "rules": {
            name: {key: queue[name][key] for key in fields}
            for name in ("primary", "gap", "supported")
        },
        "quota": queue["k"],
        "errors": queue["selectable_wrong"],
        "send_wrong": score["send"]["wrong"],
        "random": queue["random"]["value"],
        "stratified": queue["stratified"]["value"],
        "removed": {s: r["strict"] for s, r in score["removed"].items()},
        "gate": score["gate"],
        "passed": score["passed"],
    }


def render():
    data = project(
        result.verified(), result.run.verified()[0], result.source.verified()
    )
    template = TEMPLATE.read_text(encoding="utf8")
    result.need(template.count("__DATA__") == 1)
    return template.replace("__DATA__", result.h.encode(data).replace("<", r"\u003c"))


if __name__ == "__main__":
    DOC.write_text(render(), encoding="utf8", newline="\n")
