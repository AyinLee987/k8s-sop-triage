"""R266. Same-request intervals preceding the first downstream business call."""

from __future__ import annotations

from collections import Counter, defaultdict
from pathlib import Path

from scripts import completion_phase as phase

h, need, m, f = phase.h, phase.need, phase.m, phase.f
MS = m.MS
DOC = phase.DOC.with_name("FRONTEND_ENTRY.json")
DIGEST = "597be6bc23a6e9e06ef44ff2fbd570127a0c52c0b4f775504f8e288bbb1f7c89"
MARKS = (
    "home",
    "serving product page",
    "view user cart",
    "adding to cart",
    "placing order",
    "setting currency",
)
BEGIN = m.impact.strict.START
THRESHOLDS = (25, 50, 100)
NAMES = (
    "get",
    "home",
    "product",
    "cart",
    "add",
    "order",
    "currency",
    "redirect",
    "after_ad",
)


def sources(root):
    for k in (201, 233, 250):
        folder = root / f"isolated{k}"
        for row in h.get(folder / "roster.json"):
            scene = folder / row["slot"]
            obs = h.get(scene / "obs.json")
            raw = (scene / "front.txt").read_text(encoding="utf8")
            elapsed = m.read_events(raw, f.timestamp_ns(obs["since"]))
            picks = [i for i, x in enumerate(elapsed) if x.container >= 0][
                : obs["requests"]
            ]
            yield (
                str(k) + row["case"],
                [line.partition(" ")[2] for line in raw.splitlines()],
                picks,
            )
    a = phase.a
    for k, x, _ in a.m.redecision.histories():
        if k not in a.q.CASES:
            continue
        _, pages, _ = a.q.selection(x)
        offsets = a.ranges(x, pages, k)
        (p,) = [
            v["issued"]
            for v in a.m.redecision.redecision.evidence(x[:-1])["events"]
            if v["issued"] in pages
            and v["tool"] == "fetch_pod_logs"
            and a.m.parse_object(v["arguments"])["pod_name"].startswith("frontend-")
        ]
        need(offsets[p] is not None)
        yield k, pages[p][1][offsets[p] :].splitlines(), None


def route(req):
    path = "/product/{id}" if req.path.startswith("/product/") else req.path
    return m.ROUTES.index(req.method + " " + path)


def mark(steps, message, req):
    events = [(i, v) for i, v in steps if v.get("message") == message]
    if len(events) != 1:
        return None
    pos, v = events[0]
    if not f.frontend_source(v, namespace="boutique") or (
        v.get("http.req.id"),
        v.get("http.req.path"),
        v.get("http.req.method"),
        v.get("session"),
    ) != (req.request_id, req.path, req.method, req.session):
        return None
    stamp = f.timestamp_ns(v.get("timestamp"))
    if stamp is None:
        return None
    return pos, stamp


def elapsed(steps, message, req, begin):
    i = mark(steps, BEGIN, req)
    j = mark(steps, message, req)
    k = mark(steps, f._DONE, req)
    if i is None or j is None or k is None or begin is None:
        return None
    if not (i[0] < j[0] < k[0] and i[1] == begin <= j[1] <= k[1] == req.end_ns):
        return None
    full = k[1] - begin
    if not 0 <= full - int(req.took_ms) * MS < MS:
        return None
    return j[1] - begin, full


def summarize(values, n):
    need(len(values) <= n)
    out = {
        "offered": n,
        "matched": len(values),
        "missing": n - len(values),
        "max_ns": max((d for d, _ in values), default=None),
        "slow": sum(t >= 180 * MS for _, t in values),
        "cross": sum(t >= 180 * MS > t - d for d, t in values),
    }
    for ms in THRESHOLDS:
        selected = [t for d, t in values if d >= ms * MS]
        out[str(ms)] = [
            len(selected),
            sum(t >= 180 * MS for t in selected),
            sum(t >= 180 * MS > t - d for d, t in values if d >= ms * MS),
        ]
    return out


def evaluate(lines, picks, reference):
    users = f.remediate._window("\n".join(lines))[0]
    all_rows, reasons, issues = phase.pair(lines)
    need(len(users) == len(all_rows) and issues["excluded"] == 0)
    if picks is None:
        picks = list(range(len(users)))
    need(
        phase.describe(
            [all_rows[i] for i in picks], [reasons[i] for i in picks], issues
        )
        == reference
    )
    ledger = defaultdict(list)
    veto = set()
    for i, line in enumerate(lines):
        try:
            item = f.parse_object(line)
        except (ValueError, RecursionError):
            veto.update(f.ambiguous_ids(line, (BEGIN, f._DONE, f._AD, *MARKS)))
            continue
        key = item.get("http.req.id")
        if isinstance(key, str) and key:
            ledger[key].append((i, item))
    offered = Counter()
    intervals = defaultdict(list)
    for index in picks:
        req = users[index]
        row = all_rows[index]
        need((req.end_ns, req.took_ms) == (row.end, row.ms))
        key = req.request_id
        idx = route(req)
        steps = ledger[key] if key not in veto else []
        segment = elapsed(steps, MARKS[idx], req, row.begin)
        for name in [NAMES[idx + 1]] + (["get"] if idx < 3 else []):
            offered[name] += 1
            if segment is not None:
                intervals[name].append(segment)
        if idx == 5 and req.status == 302:
            offered["redirect"] += 1
            if segment is not None:
                intervals["redirect"].append((segment[1], segment[1]))
        if idx in (0, 1) and any(v.get("message") == f._AD for _, v in steps):
            offered["after_ad"] += 1
            ad = elapsed(steps, f._AD, req, row.begin)
            if ad is not None:
                intervals["after_ad"].append((ad[1] - ad[0], ad[1]))
    return {k: summarize(intervals[k], offered[k]) for k in NAMES}


def recover(root):
    reference = phase.check()
    need(phase.coverage.recover(root) == phase.coverage.check())
    out = {k: evaluate(lines, picks, reference[k]) for k, lines, picks in sources(root)}
    need(out.keys() == reference.keys())
    return out


def check():
    obj = h.get(DOC)
    need(h.digest(obj) == DIGEST)
    return obj


if __name__ == "__main__":
    from argparse import ArgumentParser

    p = ArgumentParser(description=__doc__)
    p.add_argument("--root", type=Path)
    args = p.parse_args()
    if args.root:
        need(recover(args.root.resolve()) == check())
    print(h.encode(check()))
