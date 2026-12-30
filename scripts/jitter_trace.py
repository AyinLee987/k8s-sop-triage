"""Build the offline R318 timeline from verified public R318 and R319 records."""

from pathlib import Path

from scripts import jitter_score as score
from scripts import overtake_score as overtake

h, need = score.h, score.need
TARGET = score.audit.fx.NAME
TEMPLATE = Path(__file__).with_suffix(".html")
PAGE = score.DOC.with_name("JITTER_TRACE.html")
TOKEN = "<!--DATA-->"


# Human-selected attribution passages in the final answers. Lines include blank lines.
# These pointers are annotations after delivery and never enter a model prompt or score.
PASSAGES = {
    ("H02", "original", 1): (
        85,
        "98b831531b04072b536e2e922308e2c09a2a43f704e0602fb89073c52a140c9e",
    ),
    ("H02", "F", 1): (
        48,
        "4751df7b512c925c8feda513b9b2798f62a17aedf5015067d6b1313439eb4851",
    ),
    ("H02", "F", 2): (
        52,
        "cc388531e9786d1ecc88f9c80ffd4e1598d886bf18f4ef680603ef22d3d373a2",
    ),
    ("H02", "G", 1): (
        56,
        "d99f24d0d96c0ff553ed2f1293bd4fc89a2e1e6a5f7a0d1e84b5ca726df37c06",
    ),
    ("H02", "G", 2): (
        49,
        "06a0bdca689ba50611098b761f153b28682b9d1c301c1c76f7add9df3d4647d8",
    ),
    ("H03", "original", 1): (
        49,
        "0fd1d268819b1a6a37c73a1c139167f8ac7f94cbc7ef208df33de5b36ac056b6",
    ),
    ("H03", "F", 1): (
        74,
        "32be66644a8cdd7467e8f0f44ef388e16a22ba4dc56f80cb1cb363e5c0e520cd",
    ),
    ("H03", "F", 2): (
        52,
        "3604503e3a09bbb421e222f5361e42885e336a9d6adf7b2f38a4016fe73db7fb",
    ),
    ("H03", "G", 1): (
        52,
        "3c2263bc8b17110acd2a869d5401e293972b5a8aeb306fccadd1df8fa277c0cb",
    ),
    ("H03", "G", 2): (
        58,
        "47dae34d787469518c7219567f86fc7519d5cb7e3315695527003339a071e500",
    ),
}


def check_passages(root):
    _, answers = score.trial.review(root, score.load_inputs())
    for key, (number, digest) in PASSAGES.items():
        lines = answers[key].splitlines()
        need(1 <= number <= len(lines) and h.digest(lines[number - 1]) == digest)
    return len(PASSAGES)


def check(item):
    """Match the recommendation probe shown to reviewers, including an audited recovery."""
    rows = [
        (i, row)
        for i, row in enumerate(item["probe"]["rows"], 1)
        if row["service"] == TARGET and row["mode"] == "grpc"
    ]
    if not rows:
        return [None, None, None]
    need(len(rows) == 1)
    index, row = rows[0]
    slow = row["slow"]
    for proof in item["recovered"]:
        if proof["index"] != index:
            continue
        counter = proof["counter"]
        need(proof["service"] == TARGET and slow is None)
        need(all(row[k] == counter[k] for k in ("success", "failed", "unknown")))
        slow = counter["slow"]
    return [row["success"], slow, row["failed"]]


def arm(view):
    return {
        "labels": view["recommendation"],
        "stable": view["stable"],
        "copies": view["copies"],
        "cart": view["details"][0]["credited"],
        "extra": view["extra"],
    }


def frames():
    cases = score.verified()["cases"]
    observations = score.load_inputs()["observations"]
    scenes = overtake.verified()["scenes"]
    out = []
    for k in score.CASES:
        item = observations[k]
        cues = item["cues"]
        front = cues["front"]
        route = item["simple"]
        scene = scenes[f"R318-{k}"]
        windows = score.trial.WINDOWS
        out.append(
            {
                "case": k,
                "passages": {
                    arm: [
                        v[0]
                        for (case, name, _), v in PASSAGES.items()
                        if case == k and name == arm
                    ]
                    for arm in ("original", "F", "G")
                },
                "truth": score.audit.fx.CASES[k],
                "ticket": {p: cues["ticket"][p] for p in ("p50", "p90", "p99")},
                "calls": cues["calls"],
                "failed": cues["failed_steps"],
                "front": front["step"] if front is not None else None,
                "elapsed": item["observed"]["elapsed"],
                "notes": [[n["at"], len(n["returned"])] for n in cues["notes"]],
                "check": check(item),
                **{
                    w: view[TARGET]
                    if (view := item["connections"][w]) is not None
                    else None
                    for w in windows
                },
                "clock": [item["clocks"][w]["type"] for w in windows],
                "simple": route[1] if route and route[0] == TARGET else None,
                "adjacent": scene["main"]["adjacent"] if scene is not None else None,
                "unique": scene["main"]["unique"] if scene is not None else None,
                "arms": {
                    a: arm(cases[k][a]) for a in ("original", "F", "G") if a in cases[k]
                },
            }
        )
    return out


def render(rows):
    template = TEMPLATE.read_text(encoding="utf8")
    need(rows and template.count(TOKEN) == 1)
    return template.replace(TOKEN, h.encode(rows).replace("<", r"\u003c"))


if __name__ == "__main__":
    PAGE.write_text(render(frames()), encoding="utf8", newline="\n")
