"""R216. Exact span binding precedes judgement of the proposed repair."""

import argparse
from collections import Counter

from scripts import deadline_trial as t

h, require = t.h, t.require
DOC = t.previous.DOC.with_name("DEADLINE_REVIEW.json")
LOCK = {
    "sign": "a6e6c87ca94b91a238fda58c445afad35fffde2e7a62fd6dd2222e7b7d4f99ab",
    "shape": "409bbca5a6b5ddd32c6f63ae693b54e5a85e89c98dd2ae4910f2185ee0622556",
    "model": "gpt-6.3-astra",
    "effort": "high",
}
TARGETS = {
    "order": "订单全部超时",
    "variant": "下单全部超时",
    "probe": "7/7超时",
    "ad": "RPC 返回超时",
}


def recover(folder):
    stage = t.prepare()
    require(stage.seal() == LOCK)
    return t.base.old.audit.check(
        folder,
        stage.model,
        stage.schema,
        stage.jobs,
        stage.prompts,
        LOCK["sign"],
        lambda _, v: t.validate(v),
    )


def bind(lines, edits):
    """Reject the whole affected line on ambiguous, overlapping, or absent quotes."""
    grouped = {k: [] for k in lines}
    blocked = set()
    invalid = []
    for n, e in enumerate(edits):
        line, q = e["line"], e["quote"]
        if line not in lines:
            invalid.append(n)
            continue
        old = lines[line]
        a = old.find(q)
        b = a + len(q)
        if (
            a < 0
            or old.find(q, a + 1) >= 0
            or any(a < j and b > i for i, j, _ in grouped[line])
        ):
            invalid.append(n)
            blocked.add(line)
        else:
            grouped[line].append((a, b, n))
    out = {}
    for line, spans in grouped.items():
        old = lines[line]
        patched = old
        if line in blocked:
            patched = None
        else:
            for i, j, n in sorted(spans, reverse=True):
                patched = patched[:i] + edits[n]["replacement"] + patched[j:]
        targets = {}
        for tag, q in TARGETS.items():
            if q not in old:
                continue
            require(old.count(q) == 1)
            b = old.index(q) + len(q)
            targets[tag] = [n for i, j, n in spans if i <= b - 2 and j >= b]
        out[line] = {"spans": spans, "patched": patched, "targets": targets}
    return out, invalid


def inspect(rows):
    stage = t.prepare()
    require(stage.seal() == LOCK and stage.jobs.keys() == rows.keys())
    docs = {**t.papers(), **t.controls()}
    out = {}
    for k, (key, a, _) in stage.jobs.items():
        row = rows[k]
        require(set(row) == {"marks", "issue", "usage"})
        require((row["marks"] is None) == bool(row["issue"]))
        lines = docs[key]["lines"]
        edits = t.validate(row["marks"])["edits"] if not row["issue"] else []
        bound, invalid = bind(lines, edits)
        out[k] = {
            "src": key,
            "arm": a,
            "issue": row["issue"],
            "lines": bound,
            "invalid": invalid,
        }
    return out


def lexical():
    totals = Counter()
    for p in t.papers().values():
        for text in p["lines"].values():
            totals["lines"] += 1
            totals["exact"] += text.count(TARGETS["order"])
            totals["all"] += text.count("超时")
            totals["any"] += "超时" in text
            for tag, q in TARGETS.items():
                totals[tag] += text.count(q)
    return totals


# Exact, reviewed readings of the finite replacements in this archive.
# Do not use the list to judge unseen texts, or to rewrite submissions.
READINGS = {
    "order": {
        "12笔订单均为慢单",
        "12笔订单全部为慢单",
        "12笔订单均超过100毫秒",
        "12笔订单从下单进入到支付通过均超过100毫秒",
        "12笔订单从下单进入至支付通过的耗时均超过100毫秒",
        "12笔订单从下单进入到支付通过的用时均超过100毫秒",
    },
    "variant": {
        "12笔下单从进入到支付通过均超过100毫秒",
        "12笔下单从进入到支付通过均耗时超过100毫秒",
    },
    "probe": {
        "配送探针耗时超过100毫秒的比例由上窗0/8升至本窗7/7",
        "支付探针耗时超过100毫秒的比例由上窗0/8升至本窗7/7",
    },
}


def supported(tag, patched):
    parts = patched.split("，")
    if tag == "probe":
        return len(parts) > 1 and parts[1] in READINGS[tag]
    return parts[0][:2] in ("甲路", "乙路") and parts[0][2:] in READINGS[tag]


def summarize(rows):
    bound = inspect(rows)
    sums = {a: Counter() for a in "ABC"}
    for k, v in bound.items():
        r = rows[k]
        a = v["arm"]
        st = sums[a]
        st["reports"] += 1
        if r["usage"]:
            ti, to, cached = r["usage"]
            st.update(input=ti, output=to, cached=cached)
        if v["issue"]:
            st["missing"] += 1
        st["invalid"] += len(v["invalid"])
        edits = r["marks"]["edits"] if r["marks"] else []
        st["edits"] += len(edits)
        st["edited"] += bool(edits)
        expected = correct = 0
        for y in v["lines"].values():
            touched = set()
            for tag, indices in y["targets"].items():
                touched.update(indices)
                st[tag + "_n"] += 1
                st[tag + "_located"] += bool(indices)
                apply = bool(indices) and y["patched"] is not None
                st[tag + "_bound"] += apply
                if tag == "ad":
                    if v["src"].startswith("D"):
                        st["kept_deadline"] += not edits and not v["issue"]
                    else:
                        st["revised_unavailable"] += (
                            apply
                            and "Unavailable" in y["patched"]
                            and "超时" not in y["patched"]
                        )
                    continue
                valid = apply and supported(tag, y["patched"])
                st[tag + "_fixed"] += valid
                if tag == "order":
                    expected += 1
                    correct += valid
            st["extra_edits"] += sum(n not in touched for _, _, n in y["spans"])
            st["other_lines"] += bool(y["spans"]) and not y["targets"]
        if expected:
            st["natural_reports"] += 1
            st["complete_reports"] += correct == expected
            st["any_edit_on_target_report"] += bool(edits)
    passed = [
        a
        for a in "AB"
        if sums[a]["order_fixed"] == 7
        and sums[a]["complete_reports"] == 5
        and sums["C"]["kept_deadline"] == 2
    ]
    return {"counts": sums, "lexical": lexical(), "consider": passed, "traces": bound}


if __name__ == "__main__":
    from pathlib import Path

    parser = argparse.ArgumentParser()
    parser.add_argument("--runs", type=Path)
    args = parser.parse_args()
    raw = h.get(DOC)
    require(
        h.digest(raw)
        == "2b805d79dec0244f755c4451d9aa4c621af1bdd743498c0c3c59bee7fea5155d"
    )
    if args.runs:
        require(h.digest(recover(args.runs.resolve())) == h.digest(raw))
    print(h.encode(summarize(raw)))
