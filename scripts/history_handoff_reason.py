"""R211. Blind assessment of what remains unresolved, without amending a grade."""

import argparse
from collections import Counter
from pathlib import Path

from scripts import history_handoff_score as a

require, h = a.require, a.h
DOC = a.DOC.with_name("HOLMES_HANDOFF_REASON.json")


def verify(runs):
    d = runs.resolve()
    ledger = a.archive(d)
    require(ledger == h.get(a.DOC)["results"])
    ids = {}
    codes = {}
    for k, (s, _, _) in a.t.plan().items():
        f = d / k
        result = h.decode((f / "events.jsonl").read_bytes(), f, False)["result"]
        for n, item in enumerate(result["items"], 1):
            if n != 1 and (s, n) != a.earlier.FOCUS:
                continue
            text = item["why"]
            key = h.digest(text)[:16]
            require(ids.setdefault(key, text) == text)
            codes[k + "." + str(n)] = key
    return codes


def review(labels, base):
    require(
        h.digest(base)
        == "86f04c6bcfbb3b6588e5a447234dd41f1811d4b9929034d6768e493dd93f1af7"
    )
    data, keys = labels["read"], labels["keys"]
    require(
        h.digest(keys)
        == "fa81e014ae4cfaf6ef872e8a9dfabe451625cab66e1c40304673ee855fde661c"
    )
    require(len(keys) == 56 and data.keys() == set(keys.values()))
    out = {}
    for k, (s, _, _) in a.t.plan().items():
        marks = base["results"][k]["marks"]
        for n, (_, action, _, _) in enumerate(marks, 1):
            if n != 1 and (s, n) != a.earlier.FOCUS:
                continue
            pair = data[keys[k + "." + str(n)]]
            require(
                isinstance(pair, str) and len(pair) == 2 and set(pair) <= set("LMYXU")
            )
            group = a.earlier.name(s, n)
            bucket = out.setdefault(group + "/" + action, [Counter() for _ in range(3)])
            for j, tag in enumerate(pair):
                bucket[j][tag] += 1
            bucket[2][pair] += 1
    return out


if __name__ == "__main__":
    p = argparse.ArgumentParser()
    p.add_argument("--runs", type=Path)
    args = p.parse_args()
    labels = h.get(DOC)
    if args.runs:
        require(verify(args.runs) == labels["keys"])
    print(h.encode(review(labels, h.get(a.DOC))))
