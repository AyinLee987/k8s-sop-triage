"""R386. Reveal services only after the complete decision ledger has been locked."""

import argparse
import hashlib
import io
import re
from pathlib import Path

from scripts import ticket_transfer_run as run
from scripts import ticket_transfer_score as scorer

t, h, need = run.t, run.h, run.need
DOC = t.DOC.with_name("TICKET_TRANSFER_RESULT.json")
DIGEST = "e4a7b4e398cacea3ffa4b2c1faf7ea4e2750286729a8f68c810c60a2745df1db"


def references(data, manifest):
    import pandas as pd

    run.verified()
    selected = t.verified()
    need(h.digest(dict(sorted(manifest.items()))) == t.INVENTORY)
    need([len(data), hashlib.sha256(data).hexdigest()] == manifest["cases.parquet"])
    cols = ["case", "dataset", "root_cause_service", "fault"]
    df = pd.read_parquet(io.BytesIO(data), columns=cols)
    table = df.loc[df.dataset == "RE2-TT"].set_index("case")
    keys = t.select(list(table.index))
    need(selected["order"] == h.digest(keys))
    return {
        k: {
            "service": table.loc[item, "root_cause_service"],
            "fault": table.loc[item, "fault"],
        }
        for k, item in keys.items()
    }


def report(labels):
    answers, usage = run.verified()
    pages = t.verified()["pages"]
    need(
        all(
            set(v) == {"service", "fault"}
            and t.SERVICE.fullmatch(v["service"])
            and re.fullmatch("[a-z0-9_-]+", v["fault"])
            for v in labels.values()
        )
    )
    return {
        "source": run.DIGEST,
        "labels": labels,
        "usage": usage,
        "score": scorer.score(pages, answers, labels),
    }


def verified():
    obj = h.get(DOC)
    need(h.digest(obj) == DIGEST and report(obj["labels"]) == obj)
    return obj


def payload():
    result = verified()
    cases = result["score"]["cases"]
    return {
        k: {"page": p, "decision": cases[k]}
        for k, p in t.verified()["pages"].items()
        if k in cases
    }


def render():
    page = Path(__file__).with_name("ticket_transfer_view.html")
    template = page.read_text(encoding="utf8")
    contents = h.encode(payload())
    need(template.count("__DATA__") == 1 and "<" not in contents)
    return template.replace("__DATA__", contents)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--recheck-labels", action="store_true")
    parser.add_argument("--render", action="store_true")
    args = parser.parse_args()
    result = verified()
    if args.recheck_labels:
        src = t.Reader()
        need(result["labels"] == references(src.parquet("cases.parquet"), src.files))
    if args.render:
        t.DOC.with_suffix(".html").write_text(render(), encoding="utf8", newline="\n")
    print(h.encode(result["usage"]))
    print(h.encode(result["score"]["arms"]))
