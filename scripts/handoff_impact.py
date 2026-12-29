"""R256. Do ad warnings or a failed order belong to a slow user request?"""

from __future__ import annotations

from collections import Counter, defaultdict
from pathlib import Path

from scripts import handoff_recommendation as strict
from triage.frontend_events import boutique_row

live, front, h, need = strict.live, strict.front, strict.h, strict.need
DOC = live.grade.prior.ROOT / "HANDOFF_IMPACT.json"
DIGEST = "ddd6cbe5a9ab01fca9aacaa44e8af6b16956dff466ac664bbeb9d6fb91f15814"


def actor(event):
    if front._user(event):
        return "user"
    name = event.get("session")
    if name in front.remediate.AMBIENT_SESSIONS:
        return (
            "monitor"
            if name.endswith("a001")
            else "crawler"
            if name.endswith("a002")
            else "other"
        )
    return "other"


def route(row):
    if row.get("http.req.method") == "GET":
        path = row["http.req.path"]
        if path == "/":
            return "home"
        if path.startswith("/product/"):
            return "product"
    if (
        row.get("http.req.method") == "POST"
        and row.get("http.req.path") == "/cart/checkout"
    ):
        return "order"
    return "other"


def pair(lines, pod):
    index = defaultdict(list)
    veto = set()
    total = Counter()
    missed = Counter()
    opaque = 0
    for offset, text in enumerate(lines):
        try:
            v = front.parse_object(text)
        except (ValueError, RecursionError):
            veto.update(
                front.ambiguous_ids(
                    text, (strict.START, front._AD, front._ERR, front._DONE)
                )
            )
            opaque += int(front._AD in text or front._ERR in text)
            continue
        key = v.get("http.req.id")
        kind = classify(v)
        if kind:
            total[kind] += 1
        if type(key) is not str or not key.strip() or key != key.strip():
            if kind:
                missed[kind, "id"] += 1
            continue
        if not boutique_row(v, pod):
            veto.add(key)
        index[key].append((offset, v))
    found = []
    for key, rows in index.items():
        done = [(i, v) for i, v in rows if v.get("message") == front._DONE]
        for k in (front._AD, front._ERR):
            candidates = [(i, v) for i, v in rows if v.get("message") == k]
            for pos, event in candidates:
                signal = classify(event)
                if signal is None:
                    continue
                if key in veto or len(candidates) != 1 or len(done) != 1:
                    missed[signal, "ambiguous"] += 1
                    continue
                ((i, completion),) = done
                if pos >= i or not front._match(event, completion):
                    missed[signal, "unmatched"] += 1
                    continue
                check, _ = strict.join(rows, pod, signal=k)
                elapsed = front.remediate._completed(
                    completion, key, completion["session"]
                )
                found.append(
                    (
                        i,
                        actor(completion),
                        signal,
                        route(completion),
                        elapsed.status,
                        elapsed.took_ms,
                        check,
                    )
                )
    need(
        total
        == Counter(x[2] for x in found)
        + Counter(k for (k, _), n in missed.items() for _ in range(n))
    )
    return found, {
        "warnings": dict(total),
        "missed": [[k, why, n] for (k, why), n in sorted(missed.items())],
        "opaque_markers": opaque,
    }


def classify(v):
    if v.get("message") == front._AD:
        return front._signal(v)
    if live.card_signal(v) == "refusal":
        return "refusal"
    return None


def summarize(records, left, stop):
    counts = defaultdict(Counter)
    for i, a, k, path, status, ms, check in records:
        period = "before" if i < left else "sample" if i < stop else "tail"
        group = counts[period, a, k]
        group["n"] += 1
        group[path] += 1
        group["slow"] += int(ms >= 180)
        group["ok_200"] += int(status == 200)
        group["error_500"] += int(status == 500)
        group["strict"] += int(check == "ok")
        if check != "ok":
            group["missing_" + check] += 1
        if k == "refusal":
            group["elapsed_ms"] += int(ms)
    out = {}
    for (p, a, k), v in sorted(counts.items()):
        out.setdefault(p, {}).setdefault(a, {})[k] = dict(v)
    return out


def digest_view(folder, row, reference):
    scene = folder / row["slot"]
    capture = (scene / "front.txt").read_text(encoding="utf8")
    pods = set()
    for seat in row["seats"].values():
        d = folder / "seats" / seat
        need(strict.receipts.exact_delivery(d, capture))
        for x in live.r.read_numbered(d / "observed"):
            if x["data"] == capture:
                cmd = x["args"]["command"].split()
                need(
                    cmd[0] == "logs"
                    and cmd[1].startswith("frontend-")
                    and cmd[2:] in ([], ["server"])
                    and x["sha"] == strict.receipts.checksum(capture)
                )
                pods.add(cmd[1])
    (pod,) = pods
    raw = [line.partition(" ")[2] for line in capture.splitlines()]
    obs = h.get(scene / "obs.json")
    base = reference["frontend"]
    info = base["alignment"]
    left = info["pre_lines"]
    cuts, _ = front._cuts(raw[left:], obs)
    need(cuts and len(cuts) == info["cuts"] and info["status"] == "matched_prefix")
    found, meta = pair(raw, pod)
    results = [summarize(found, left, left + c) for c in cuts]
    view = results[0]
    for period in ("before", "sample", "tail"):
        data = view.get(period, {}).get("user", {})
        need(all(x.get(period, {}).get("user", {}) == data for x in results))
        for name, stats in base[period]["signals"].items():
            if not name.startswith("ad_"):
                continue
            stat = data.get(name, {})
            need(
                stats["linked"] == stat.get("n", 0)
                and stats["slow_180ms"] == stat.get("slow", 0)
            )
    card = live.refusal(capture, obs, base)
    sample = view.get("sample", {}).get("user", {}).get("refusal", {})
    need(
        card["observed"] == sample.get("n", 0)
        and card["slow_180ms"] == sample.get("slow", 0)
    )
    changes = sum(x != view for x in results)
    return {
        **meta,
        "cuts": len(cuts),
        "start_equal_views": len(cuts) - changes,
        "receivers": len(row["seats"]),
        "inversions": info["inversions"],
        "opaque_lines": info["opaque_lines"],
        "users": obs["requests"],
        "slow": base["sample"]["slow_180ms"],
        "first_cut": view,
        "last_cut": results[-1] if changes else None,
    }


def recover(root):
    data = {}
    for v in ("201", "233", "250"):
        lab = root / ("isolated" + v)
        (row,) = [item for item in h.get(lab / "roster.json") if item["case"] == "FV08"]
        if v == "201":
            ref = strict.receipts.verify(lab)["FV08"]
        elif v == "233":
            ref = live.r.recover(lab)["scenes"]["FV08"]
        else:
            ref = live.trials(lab)["scenes"]["FV08"]
        data[v] = digest_view(lab, row, ref)
    return data


def check():
    data = h.get(DOC)
    need(h.digest(data) == DIGEST)
    return data


if __name__ == "__main__":
    from argparse import ArgumentParser

    p = ArgumentParser(description=__doc__)
    p.add_argument("--root", type=Path)
    args = p.parse_args()
    if args.root:
        need(recover(args.root.resolve()) == check())
    print(h.encode(check()))
