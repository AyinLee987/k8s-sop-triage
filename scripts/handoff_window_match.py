"""R257. Check identifiable completion windows without inferring the agent's private decisions."""

from __future__ import annotations

import re
from collections import Counter
from pathlib import Path
from typing import NamedTuple

from scripts import handoff_impact as impact
from scripts import log_retry_receipts as receipts

front, h, need = impact.front, impact.h, impact.need
DOC = impact.DOC.with_name("HANDOFF_WINDOW_MATCH.json")
DIGEST = "77b1412aa38fc7b510e5dd14969a9d079cd2d354f8dbc2d9725b6a7754e1654a"
MS = 10**6
SEC = 1000 * MS
ROUTES = (
    "GET /",
    "GET /product/{id}",
    "GET /cart",
    "POST /cart",
    "POST /cart/checkout",
    "POST /setCurrency",
)


class Event(NamedTuple):
    container: int
    application: int
    route: int
    ms: int
    status: int
    ad: bool
    card: bool
    offset: int


def profile(rows):
    ordered = sorted(e.ms for e in rows)
    need(ordered)
    return [round(ordered[int(len(rows) * p)]) for p in (0.5, 0.9, 0.99)]


def histogram(rows):
    c = Counter(e.route for e in rows)
    need(c.keys() <= set(range(len(ROUTES))))
    return [c[i] for i in range(len(ROUTES))]


def stats(rows, ref):
    markers = {e.offset for e in ref}

    def changes(predicate):
        return len(
            {e.offset for e in ref if predicate(e)}
            ^ {e.offset for e in rows if predicate(e)}
        )

    return {
        "n": len(rows),
        "routes": histogram(rows),
        "p": profile(rows),
        "last_ns": list(rows[-1][:2]),
        "imported": sum(e.offset not in markers for e in rows),
        "excluded": len(markers - {e.offset for e in rows}),
        "slow": sum(e.ms >= 180 for e in rows),
        "changed_slow": changes(lambda e: e.ms >= 180),
        "http500": sum(e.status == 500 for e in rows),
        "changed_errors": changes(lambda e: e.status == 500),
        "order": sum(e.route == 4 for e in rows),
        "refused": sum(e.card for e in rows),
        "changed_refused": changes(lambda e: e.card),
        "ad_refused": sum(e.ad for e in rows),
    }


def variants(rows, n, seconds):
    out = {}
    for c, name in enumerate(("container", "application")):
        eligible = [e for e in rows if e[c] >= 0]
        need(len(eligible) >= n)
        out[name + "_file"] = eligible[:n]
        out[name + "_ordered"] = sorted(eligible, key=lambda e: e[c])[:n]
        out[name + "_nominal"] = [e for e in eligible if e[c] < seconds * SEC]
    return out


def find(rows, n, anchor, targets):
    """Screen all consecutive windows on counts, then check quantiles and terminal record."""
    need(0 < n <= len(rows) and 0 <= anchor <= len(rows) - n)
    counts = histogram(rows[:n])
    out = {k: {"counts": [], "quantiles": [], "matches": []} for k in targets}
    for offset in range(len(rows) - n + 1):
        if offset:
            counts[rows[offset - 1].route] -= 1
            counts[rows[offset + n - 1].route] += 1
        for arm, (bins, p, last) in targets.items():
            if counts != bins:
                continue
            diff = offset - anchor
            record = out[arm]
            record["counts"].append(diff)
            if profile(rows[offset : offset + n]) != p:
                continue
            record["quantiles"].append(diff)
            # The report gives one time to the nearest millisecond, without a clock label.
            if last is None or any(
                (t + MS // 2) // MS == last for t in rows[offset + n - 1][:2]
            ):
                record["matches"].append(diff)
    return out


def read_events(raw, start):
    clocks = {}
    lines = []
    for i, l in enumerate(raw.splitlines()):
        ts, _, line = l.partition(" ")
        lines.append(line)
        try:
            v = front.parse_object(line)
        except (ValueError, RecursionError):
            continue
        if v.get("message") != front._DONE or not front._user(v):
            continue
        key = v.get("http.req.id")
        need(key and key not in clocks)
        clocks[key] = (front.timestamp_ns(ts), i)
    ads = front._links(lines)[0]
    orders = front._links(lines, classify=impact.live.card_signal)[0]
    users, _, _, dup, invalid, _ = front.remediate._window("\n".join(lines))
    need(not dup and not invalid and len(users) == len(clocks))
    out = []
    for r in users:
        path = "/product/{id}" if r.path.startswith("/product/") else r.path
        idx = ROUTES.index(r.method + " " + path)
        key = r.request_id
        t, i = clocks[key]
        need(t is not None and r.end_ns is not None and r.took_ms == int(r.took_ms))
        out.append(
            Event(
                t - start,
                r.end_ns - start,
                idx,
                int(r.took_ms),
                r.status,
                any(k == "ad_refused" for _, k in ads.get(key, ())),
                any(k == "refusal" for _, k in orders.get(key, ())),
                i,
            )
        )
    need([v.offset for v in out] == sorted(v.offset for v in out))
    return out


def parse(text, a, origin):
    lines = text.splitlines()
    need("20:02:02" in lines[2] and "511" in lines[2])
    labels = {}
    for row in lines[10:16]:
        cells = row.split("|")
        route = cells[1].strip().strip(chr(96))
        labels[route] = int(cells[4 if a == "B" else 3].strip().split("，")[0])
    bins = [labels[k] for k in ROUTES]
    need(sum(bins) == 511)
    if a == "B":
        need("**7 / 59 / 126 / 279**" in lines[16] and "515" in lines[18])
        p = [7, 59, 126]
    else:
        need(re.search(r"\b7 */ *63 */ *126\b", lines[17] if a == "A" else lines[2]))
        p = [7, 63, 126]
    last = None
    if a != "C":
        (token,) = re.findall(r"20:04:\d\d\.\d{3}", lines[2])
        last = (
            front.timestamp_ns(origin[:11] + token + "Z") - front.timestamp_ns(origin)
        ) // MS
    return bins, p, last


def source(root):
    lab = root / "isolated233"
    (row,) = [v for v in receipts.manifest(lab) if v["case"] == "FV08"]
    ref = receipts.observe(lab, row)
    scene = lab / row["slot"]
    obs = h.get(scene / "obs.json")
    raw = (scene / "front.txt").read_text(encoding="utf8")
    texts = {}
    positions = {}
    for a, s in row["seats"].items():
        folder = lab / "seats" / s
        answer = (folder / "answer.md").read_bytes()
        receipts.grade.live.old.verify_bytes(answer, folder / "receipt")
        texts[a] = answer.decode("utf-8-sig")
        (positions[a],) = receipts.live.exact_delivery(folder, raw)
    return obs, raw, ref, texts, positions


def recover(root):
    obs, raw, ref, texts, positions = source(root)
    rows = read_events(raw, front.timestamp_ns(obs["since"]))
    n = obs["requests"]
    windows = variants(rows, n, obs["seconds"])
    actual = windows["container_file"]
    anchor = rows.index(actual[0])
    need(
        actual == rows[anchor : anchor + n]
        and anchor == ref["frontend"]["before"]["requests"]
    )
    need(profile(actual) == [obs[f"p{x}_ms"] for x in (50, 90, 99)])
    need(
        histogram(actual)[0] == obs["home_get_2xx"]
        and histogram(actual)[2] == obs["cart_get_2xx"]
    )
    latest = impact.check()["233"]["first_cut"]["sample"]["user"]
    need(
        sum(e.ad for e in actual) == latest["ad_refused"]["n"]
        and sum(e.card for e in actual) == latest["refusal"]["n"]
    )
    targets = {a: parse(t, a, obs["since"]) for a, t in texts.items()}
    found = find(rows, n, anchor, targets)
    table = {}
    for a, (bins, p, last) in targets.items():
        match = found[a]
        table[a] = {
            "routes": bins,
            "p": p,
            "last_ms": last,
            "counts": len(match["counts"]),
            "quantiles": len(match["quantiles"]),
            "matches": match["matches"],
            "candidates": [
                stats(rows[anchor + d : anchor + d + n], actual)
                for d in match["matches"]
            ],
        }
    return {
        "total": len(rows),
        "trials": len(rows) - n + 1,
        "anchor": anchor,
        "positions": positions,
        "variants": {k: stats(v, actual) for k, v in windows.items()},
        "reports": table,
    }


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
