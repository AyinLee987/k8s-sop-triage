"""R410. Compare free third opinions to two frozen independent service picks."""


def need(condition):
    if not condition:
        raise ValueError("inconsistent R410 evidence or outcomes")


def choose(row, method):
    name = row["T"]
    if method in ("H_old", "H_new"):
        return name if name in (row["a"], row["b"]) else row[method[2:]]
    return None if method == "reject" else row[method]


def judge(a, b, service):
    return tuple(k for k, x in enumerate((a, b), 1) if x != service)


def measures(rows, keys, method):
    hits = {
        a: set()
        for a in (
            "service",
            "earliest",
            "exact",
            "fortuitous_both",
            "missing",
            "false_alarm",
            "wrong_send_missed",
            "right_send_rejected",
        )
    }
    for k in keys:
        row = rows[k]
        a, b, sent, actual = (row[f] for f in ("a", "b", "send", "truth"))
        label = judge(a, b, actual)
        selected = choose(row, method)
        if selected is None and method != "reject":
            hits["missing"].add(k)
            if sent and b != actual:
                hits["wrong_send_missed"].add(k)
            continue
        pred = judge(a, b, selected)
        if selected == actual:
            hits["service"].add(k)
        if pred[:1] == label[:1]:
            hits["earliest"].add(k)
        if pred == label:
            hits["exact"].add(k)
            if selected != actual and len(label) == 2 and method != "reject":
                hits["fortuitous_both"].add(k)
        if not label and pred:
            hits["false_alarm"].add(k)
        if sent and 2 in label and 2 not in pred:
            hits["wrong_send_missed"].add(k)
        if sent and 2 not in label and 2 in pred:
            hits["right_send_rejected"].add(k)
    need(hits["service"] <= hits["exact"] <= hits["earliest"])
    return {key: sorted(v) for key, v in hits.items()}


def compare(left, right):
    diff = {}
    for key in (
        "service",
        "earliest",
        "exact",
        "wrong_send_missed",
        "right_send_rejected",
    ):
        before, after = set(left[key]), set(right[key])
        if key.endswith(("rejected", "missed")):
            before, after = after, before
        diff[key] = {"gain": sorted(after - before), "loss": sorted(before - after)}
    return diff


def group(rows, keys, methods):
    return {
        "ids": sorted(keys),
        "methods": {m: measures(rows, keys, m) for m in methods},
    }


def score(rows, repeated=False):
    for row in rows.values():
        need(
            all(isinstance(row[k], str) and row[k].strip() for k in ("a", "b", "truth"))
        )
        need(type(row["send"]) is bool)
        need(
            all(
                row[k] is None or (isinstance(row[k], str) and row[k].strip())
                for k in ("M", "T", "old", "new")
            )
        )
    change = {k for k, r in rows.items() if r["a"] != r["b"]}
    same = rows.keys() - change
    both = {k for k in change if rows[k]["truth"] not in (rows[k]["a"], rows[k]["b"])}
    direct = {k for k in change if rows[k]["T"] in (rows[k]["a"], rows[k]["b"])}
    names = ["a", "b", "reject", "M", "T"]
    if repeated:
        need(all(rows[k][m] for k in change for m in ("old", "new")))
        names += ["old", "new", "H_old", "H_new"]
    changed = group(rows, change, names)
    m = changed["methods"]
    triggered = group(rows, direct, names)
    tr = triggered["methods"]
    correct_send = {
        k for k in change if rows[k]["send"] and rows[k]["b"] == rows[k]["truth"]
    }
    wrong_send = {
        k for k in change if rows[k]["send"] and rows[k]["b"] != rows[k]["truth"]
    }
    diffs = {}
    gate = {"not_below_last": len(tr["T"]["service"]) >= len(tr["b"]["service"])}
    if repeated:
        gate["saved"] = len(direct) >= 9
        for p in ["old", "new"]:
            hp = "H_" + p
            diffs[p] = {arm: compare(m[p], m[arm]) for arm in (hp, "T", "M")}
            need(diffs[p][hp] == compare(tr[p], tr["T"]))
            gate[p] = not any(v["loss"] for v in diffs[p][hp].values())
    return {
        "changed": changed,
        "trigger": triggered,
        "fallback": sorted(change - direct),
        "both": group(rows, both, names),
        "direct_both": sorted(direct & both),
        "same": group(rows, same, ["b", "T"]),
        "right_send": sorted(correct_send),
        "wrong_send": sorted(wrong_send),
        "diffs": diffs,
        "gate": gate,
    }
