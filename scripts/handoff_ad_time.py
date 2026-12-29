"""R251–252. Conditional bounds on direct ad waiting in two live samples.

A feasible result is a time bound under stated coverage and ordering assumptions.
No user or product identifiers are output. Missing data never give a zero wait.
"""

from __future__ import annotations

from argparse import ArgumentParser
from collections import defaultdict
from pathlib import Path
from typing import NamedTuple

from scripts import handoff_live as live
from scripts import history_live_front as front
from triage import recommendation_match as rec
from triage.frontend_events import boutique_row

need, h = live.need, live.h
MS = 10**6
DELAYS = (0, 1, 5, 10, 25, 100)
DOC = live.grade.prior.ROOT / "HANDOFF_AD_TIME.json"
DIGEST = "d5f6b1f857b498f732fd43cdcd6b3370328d9a8a33fb4be96b5710fe30a05577"


class Page(NamedTuple):
    product: str
    enter: int
    ad: int
    end: int
    ms: int


def intersect(xs, ys):
    """Intersection of sorted disjoint closed intervals, in integer nanoseconds."""
    i = j = 0
    result = []
    while i < len(xs) and j < len(ys):
        lo = max(xs[i][0], ys[j][0])
        hi = min(xs[i][1], ys[j][1])
        if lo <= hi:
            result.append((lo, hi))
        if xs[i][1] < ys[j][1]:
            i += 1
        else:
            j += 1
    return result


def offsets(page, recommendations):
    """Relative shifts putting some eligible recommendation in the page interval."""
    merged = []
    for stamp, items in reversed(recommendations):
        if page.product in items:
            continue
        lo, hi = page.enter - stamp, page.ad - stamp
        if merged and lo <= merged[-1][1] + 1:
            merged[-1] = (merged[-1][0], max(hi, merged[-1][1]))
        else:
            merged.append((lo, hi))
    return merged


def calibration(controls, recommendations):
    allowed = None
    for page in controls:
        need(page.ms < 180)
        choices = offsets(page, recommendations)
        allowed = choices if allowed is None else intersect(allowed, choices)
        if not allowed:
            break
    return allowed


def bound(page, recommendations, shifts, *, exclude=True):
    need(page.ms >= 180 and page.enter <= page.ad <= page.end)
    if not shifts:
        return None
    candidates = []
    for stamp, items in recommendations:
        if exclude and page.product in items:
            continue
        eligible = intersect(shifts, [(page.enter - stamp, page.ad - stamp)])
        if eligible:
            candidates.append(page.ad - (stamp + eligible[0][0]))
    if not candidates:
        return None
    ceiling = max(candidates)
    return {
        "possible": len(candidates),
        "ceiling_ns": ceiling,
        "below_excess": ceiling < (page.ms - 180) * MS,
    }


def analyze(pages, recommendations):
    need(list(recommendations) == sorted(recommendations, key=lambda r: r[0]))
    controls = [p for p in pages if p.ms < 180]
    shifts = calibration(controls, recommendations)
    results = []
    for p in pages:
        if p.ms < 180:
            continue
        results.append(
            {
                "observed_ms": p.ms,
                "after_error_ns": p.end - p.ad,
                "temporal": bound(p, recommendations, [(0, 0)], exclude=False),
                "sensitivity": {
                    str(i): bound(p, recommendations, [(-i * MS, i * MS)])
                    for i in DELAYS
                },
                "adjusted": bound(p, recommendations, shifts),
            }
        )
    return {
        "controls": len(controls),
        "shift_ranges_ns": None if shifts is None else [list(v) for v in shifts],
        "targets": results,
    }


def page_for(row, events, *, use_end=False):
    product = rec._PRODUCT.fullmatch(row.path)[1]

    def one(kind):
        candidates = [x for x in events if x["message"] == kind]
        need(len(candidates) == 1)
        return candidates[0]

    first = one("request started")
    entry = one("serving product page")
    last = one("request complete")
    need(entry.get("id") == product)
    need(not any(x["message"] == front._REC for x in events))
    need(
        all(
            x.get("session") == row.session
            and x.get("http.req.path") == row.path
            and x.get("http.req.method") == "GET"
            for x in events
        )
    )
    ordered = [first, entry, last] if use_end else [first, entry, one(front._AD), last]
    need(ordered == [x for x in events if x in ordered])
    stamps = [front.timestamp_ns(x.get("timestamp")) for x in ordered]
    need(None not in stamps and stamps == sorted(stamps))
    start, enter, ad, end = [*stamps, stamps[-1]] if use_end else stamps
    need(end == row.end_ns and int(row.took_ms) == row.took_ms)
    need(row.took_ms * MS <= end - start < (row.took_ms + 1) * MS)
    return Page(product, enter, ad, end, int(row.took_ms))


def extract(capture, pod, obs, *, fast_controls=False):
    since = front.timestamp_ns(obs["since"])
    rows = capture.splitlines()
    lines = [line.partition(" ")[2] for line in rows]
    stamps = [front.timestamp_ns(line.partition(" ")[0]) for line in rows]
    need(None not in stamps and stamps == sorted(stamps))
    left = next(i for i, v in enumerate(stamps) if v >= since)
    cuts, _ = front._cuts(lines[left:], obs)
    need(cuts)
    sampled = front.remediate._window("\n".join(lines[left : left + min(cuts)]))[0]
    need(len(sampled) == obs["requests"])
    linked, _, _ = front._links(lines)
    events = defaultdict(list)
    veto = set()
    for line in lines:
        try:
            v = front.parse_object(line)
        except (ValueError, RecursionError):
            veto.update(
                front.ambiguous_ids(
                    line,
                    (
                        front._AD,
                        front._REC,
                        "serving product page",
                        "request started",
                        front._DONE,
                    ),
                )
            )
            continue
        key = v.get("http.req.id")
        if not isinstance(key, str) or not key:
            continue
        if not boutique_row(v, pod):
            veto.add(key)
        events[key].append(v)
    accepted = []
    total = excluded = slow_excluded = 0
    for row in sampled:
        if (
            row.method != "GET"
            or row.status != 200
            or not rec._PRODUCT.fullmatch(row.path)
        ):
            continue
        if fast_controls:
            if row.took_ms >= 180:
                continue
        elif not any(
            kind.startswith("ad_") for _, kind in linked.get(row.request_id, ())
        ):
            continue
        total += 1
        try:
            need(row.request_id not in veto)
            accepted.append(
                page_for(row, events[row.request_id], use_end=fast_controls)
            )
        except (ValueError, KeyError, TypeError):
            excluded += 1
            slow_excluded += int(row.took_ms >= 180)
    if fast_controls:
        return accepted, {"fast": total, "excluded_fast": excluded}
    return accepted, {
        "product_with_ad_error": total,
        "excluded": excluded,
        "slow_excluded": slow_excluded,
    }


def single_servers(raw):
    servers = set()
    for row in raw.splitlines():
        obj = front.parse_object(row)
        meta = obj.get("metadata", {})
        containers = obj.get("spec", {}).get("containers", [])
        if (
            obj.get("kind") == "Pod"
            and meta.get("namespace") == "boutique"
            and [v.get("name") for v in containers] == ["server"]
        ):
            servers.add(meta["name"])
    return servers


def source(folder):
    items = {}
    single = set()
    for row in live.r.read_numbered(folder / "observed"):
        args = row["args"]
        if set(args) != {"command"}:
            continue
        cmd = args["command"].split()
        if cmd == ["pods"]:
            need(row["sha"] == live.r.live.checksum(row["data"]))
            single = single_servers(row["data"])
            continue
        if len(cmd) < 2 or cmd[0] != "logs":
            continue
        if cmd[1].startswith("frontend-") and len(cmd) == 2:
            key = "front"
        elif cmd[1].startswith("recommendationservice-") and (
            cmd[2:] == ["server"] or (len(cmd) == 2 and cmd[1] in single)
        ):
            key = "rec"
        else:
            continue
        need(row["sha"] == live.r.live.checksum(row["data"]))
        items.setdefault(key, (cmd[1], row["data"]))
    return items


def recommended(pod, raw):
    texts = []
    other = 0
    for row in raw.splitlines():
        line = row.partition(" ")[2]
        if "[Recv ListRecommendations]" not in line:
            other += 1
            continue
        event = front.parse_object(line)
        need(rec.identifiers(event) is not None)
        need(all(event.get(k, pod) == pod for k in rec.BOUTIQUE_POD_FIELDS))
        need(
            event.get("app", "recommendationservice") == "recommendationservice"
            and event.get("namespace", "boutique") == "boutique"
            and rec.app_source(event)
        )
        texts.append(line)
    parsed = rec._recommend("\n".join(texts))
    need(len(parsed) > 0 and len(parsed) == len(texts))
    return parsed, other


def recover(lab, *, timing_only=False):
    roster = live.seal(lab)
    row = roster[0]
    need(row["case"] == "FV08")
    scene = lab / row["slot"]
    readers = {arm: source(lab / "seats" / s) for arm, s in row["seats"].items()}
    pages = readers["A"]
    same = sum(view == pages for view in readers.values())
    pod, capture = pages["front"]
    need(capture.rstrip() == (scene / "front.txt").read_text(encoding="utf8").rstrip())
    accepted, account = extract(capture, pod, h.get(scene / "obs.json"))
    parsed, skipped = recommended(*pages["rec"])
    if timing_only:
        parsed = [(stamp, ()) for stamp, _ in parsed]
    return {
        **account,
        "same_views": same,
        "recommendations": len(parsed),
        "other_lines": skipped,
        **analyze(accepted, parsed),
    }


def catalog_errors(raw, since):
    """Count interleaved stack markers separately. They are not request IDs."""
    offsets = []
    counts = {"tracebacks": 0, "list_products": 0, "unavailable": 0}
    for row in raw.splitlines():
        stamp, _, line = row.partition(" ")
        if "[Recv ListRecommendations]" in line:
            continue
        stamp = front.timestamp_ns(stamp)
        need(stamp is not None and stamp < since)
        if line.strip() == "Traceback (most recent call last):":
            counts["tracebacks"] += 1
        elif "product_catalog_stub.ListProducts(" in line:
            counts["list_products"] += 1
        elif line.strip() == "status = StatusCode.UNAVAILABLE":
            counts["unavailable"] += 1
        else:
            continue
        offsets.append(stamp - since)
    return {
        **counts,
        "first_ns": min(offsets, default=None),
        "last_ns": max(offsets, default=None),
    }


def recover_timeout(lab):
    row = live.seal(lab)[1]
    need(row["case"] == "FV01")
    scene = lab / row["slot"]
    readers = {arm: source(lab / "seats" / s) for arm, s in row["seats"].items()}
    pages = readers["A"]
    pod, capture = pages["front"]
    need(capture.rstrip() == (scene / "front.txt").read_text(encoding="utf8").rstrip())
    obs = h.get(scene / "obs.json")
    original, account = extract(capture, pod, obs)
    expanded, fast = extract(capture, pod, obs, fast_controls=True)
    targets = [p for p in original if p.ms >= 180]
    parsed, skipped = recommended(*pages["rec"])
    return {
        **account,
        **fast,
        "same_views": sum(view == pages for view in readers.values()),
        "recommendations": len(parsed),
        "other_lines": skipped,
        "catalog_stacks": catalog_errors(
            pages["rec"][1], front.timestamp_ns(obs["since"])
        ),
        "strict": analyze(original, parsed),
        "wide": analyze(expanded + targets, parsed),
        "time_only": analyze(expanded + targets, [(s, ()) for s, _ in parsed]),
    }


def check_timeout():
    data = h.get(DOC.with_name("HANDOFF_AD_TIMEOUT.json"))
    need(
        h.digest(data)
        == "7c7cdf9134d02a5f966050ca407a03a4658eb41dadf28b9abb3ce7ad223971b6"
    )
    return data


def check():
    data = h.get(DOC)
    need(h.digest(data) == DIGEST)
    return data


if __name__ == "__main__":
    p = ArgumentParser(description=__doc__)
    p.add_argument("--lab", type=Path)
    modes = p.add_mutually_exclusive_group()
    modes.add_argument("--timing-only", action="store_true")
    modes.add_argument("--timeout", action="store_true")
    opts = p.parse_args()
    if opts.timeout:
        if opts.lab:
            need(recover_timeout(opts.lab.resolve()) == check_timeout())
        print(h.encode(check_timeout()))
        raise SystemExit
    if opts.timing_only:
        if not opts.lab:
            p.error("timing-only replay requires the archived lab")
        plain = recover(opts.lab.resolve(), timing_only=True)
        need(
            h.digest(plain)
            == "4da0a93bc4d87f5283164391bb9368f35e723a45932dbaa2dd72e428a0afd1c8"
        )
        print(h.encode(plain))
        raise SystemExit
    if opts.lab:
        need(recover(opts.lab.resolve()) == check())
    print(h.encode(check()))
