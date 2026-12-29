"""R232. Numeric context coverage on the 36 signed Codex FL/FV reports.

Hit counts locate candidates for reading. They cannot establish what any sentence means.
"""

import argparse
import re
from collections import Counter
from pathlib import Path
from random import Random

from scripts import history_first as prior
from scripts import monitor_quota_edit as e

h, need = e.h, e.need
MANIFEST = "e4e8b390f9cfc731391900e9bc724b67660ac7cb55cc613d808e04a6c566c19d"
TIME = re.compile(r"[\d.]\s*(?:ms(?![a-z])|毫秒|微秒)", re.IGNORECASE)
LIMIT = re.compile(r"配额|额度|预算|quota|上限|限额|每.{0,3}周期", re.IGNORECASE)
MILLI = re.compile(r"(?<![.0-9])25\s*m(?![a-zA-Z])")
PHRASE = re.compile(
    r"每.{0,20}(?:周期|period|请求|页面)|(?:周期|period).{0,13}(?:可用|只|配额|预算|毫秒|ms)|cpu\.max|cfs_quota|cfs_period|必然|每个.{0,5}都",
    re.IGNORECASE,
)


def originals(lab):
    prior.archive(lab)
    docs = {}
    for row in h.get(lab / "roster.json"):
        if row["case"] not in prior.screen.CASES:
            continue
        for model, key in row["seats"].items():
            d = lab / "seats" / key
            raw = (d / "answer.md").read_bytes()
            prior.screen.old.verify_bytes(raw, d / "receipt")
            name = row["case"] + "-" + prior.screen.old.AUTHORS[model]
            need(name not in docs)
            docs[name] = e.redact(raw.decode("utf-8-sig"))
    need(len(docs) == 36 and h.digest(docs) == MANIFEST)
    return docs


def mapping(docs, arm):
    need(arm in ("A", "B"))
    names = sorted(docs)
    Random("cross232-" + arm).shuffle(names)
    return {f"{arm}{i:02}": name for i, name in enumerate(names, 1)}


def verify_panels(docs, base):
    for arm in "AB":
        folder = base / arm
        tags = mapping(docs, arm)
        need({f.stem for f in folder.glob("*.txt")} == tags.keys())
        for key, name in tags.items():
            need((folder / (key + ".txt")).read_text(encoding="utf8") == docs[name])


def screen(text):
    lines = [s[4:] for s in text.splitlines()]
    return {
        "lines": len(lines),
        "mention": int(bool(re.search("限流|throttl|CFS", text, re.IGNORECASE))),
        "m25": int(any(MILLI.search(line) for line in lines)),
        "limit_and_time": sum(bool(LIMIT.search(s) and TIME.search(s)) for s in lines),
        "wording": sum(bool(PHRASE.search(s)) for s in lines),
        "legacy": len(list(e.quota.legacy.scan("\n".join(lines)))),
    }


def tally(docs):
    totals = {}
    for name, text in docs.items():
        model = name.split("-")[-1]
        row = totals.setdefault(model, Counter(reports=0))
        row.update(screen(text))
        row["reports"] += 1
    return totals


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("lab", type=Path)
    parser.add_argument("--panels", type=Path)
    args = parser.parse_args()
    docs = originals(args.lab)
    if args.panels:
        verify_panels(docs, args.panels)
    print(h.encode(tally(docs)))
