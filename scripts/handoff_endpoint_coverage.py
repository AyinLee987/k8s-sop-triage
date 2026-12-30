"""R260. Audit whether a last-request check has inputs beyond its discovery case."""

from __future__ import annotations

import re
from pathlib import Path

from scripts import handoff_endpoint as ep
from scripts import handoff_live as live
from scripts import history_live as t
from scripts import history_live_receipts as first

m, h, need = ep.m, ep.h, ep.need
DOC = m.DOC.with_name("HANDOFF_ENDPOINT_COVERAGE.json")
DIGEST = "758d498dda2264b094214c17e4c8405c0f35660ab1763917346ba1f5002a0012"

# Reviewed on the signed natural texts. These are annotations, not a general parser.
# Row indices refer to the time claim and count. A boundary is not a completion.
REVIEW = {
    "201FV01sol": (5, 5, "about"),
    "201FV01astra": (7, 9, "range"),
    "201FV08sol": None,
    "201FV08astra": (9, 11, "about"),
    "233FV08A": (3, 3, "last"),
    "233FV08B": (3, 3, "last"),
    "233FV08C": (3, 3, "range"),
    "233FL06A": (3, 3, "range"),
    "233FL06B": (3, 3, "about"),
    "233FL06C": (3, 3, "range"),
    "250FV08A": (3, 3, "range"),
    "250FV08B": (3, 3, "range"),
    "250FV08C": (3, 3, "range"),
    "250FV01A": (3, 3, "about"),
    "250FV01B": (3, 3, "range"),
    "250FV01C": (3, 3, "range"),
}


def reviewed(key, answer, obs):
    annotation = REVIEW[key]
    if annotation is None:
        need(answer is None)
        return {"kind": "missing"}
    i, j, kind = annotation
    lines = answer.splitlines()
    start = obs["since"]
    n = obs["requests"]
    header = lines[i - 1]
    need(start[11:19] in header and re.search(rf"(?<!\d){n}(?!\d)", lines[j - 1]))
    suffix = header.split(start[11:19], 1)[1]
    times = re.findall(r"\d\d:\d\d:\d\d(?:\.\d+)?", suffix)
    token = times[1 if key == "233FL06C" else 0]
    precision = len(token.partition(".")[2])
    dur = m.front.timestamp_ns(start[:11] + token + "Z") - m.front.timestamp_ns(start)
    need(0 < dur and abs(dur - obs["seconds"] * m.SEC) < 5 * m.SEC)
    if kind == "last":
        need(precision == 3 and ep.claim(header, start) == dur // m.MS)
    else:
        need(not re.search("末条为|最后一笔完成于", header))
    if kind == "about":
        need("约" in suffix)
    return {"kind": kind, "lines": [i, j], "digits": precision, "end_ms": dur // m.MS}


def confirm(rows, obs):
    n = obs["requests"]
    p = [obs[f"p{x}_ms"] for x in (50, 90, 99)]
    clocks = m.variants(rows, n, obs["seconds"])
    accepted = {}
    for name, values in clocks.items():
        if name.endswith("_nominal"):
            continue
        accepted[name] = (
            len(values) == n
            and m.profile(values) == p
            and (
                sum(e.ms >= 180 for e in values) == obs["slow_180ms"]
                and sum(e.status == 500 for e in values) == obs["http_500"]
            )
        )
    return accepted


def eligible(note, received, agreement):
    return (
        note["kind"] == "last"
        and note["digits"] == 3
        and bool(received)
        and len(agreement) == 4
        and all(agreement.values())
    )


def alternate(text, events, start):
    """Only B explicitly contrasts a half-open alternative with a count cut."""
    line = text.splitlines()[18]
    need("取满 166 秒至 20:04:48 前" in line and "**515**" in line)
    limit = m.front.timestamp_ns(start[:11] + "20:04:48Z") - m.front.timestamp_ns(start)
    need(limit == 166 * m.SEC)
    return {
        "line": 19,
        "claimed": 515,
        "counts": [sum(0 <= r[c] < limit for r in events) for c in [0, 1]],
    }


def recover(root):
    table = {}
    scenes = {}
    for k in (201, 233, 250):
        lab = root / f"isolated{k}"
        records = (
            first.verify(lab)
            if k == 201
            else live.r.recover(lab)["scenes"]
            if k == 233
            else live.trials(lab)["scenes"]
        )
        for row in h.get(lab / "roster.json"):
            case = row["case"]
            name = str(k) + case
            scene = lab / row["slot"]
            obs = h.get(scene / "obs.json")
            capture = (scene / "front.txt").read_text(encoding="utf8")
            events = m.read_events(capture, m.front.timestamp_ns(obs["since"]))
            agreement = confirm(events, obs)
            scenes[name] = {"n": obs["requests"], "agree": agreement}
            for arm, seat in row["seats"].items():
                a = t.old.AUTHORS[arm] if k == 201 else arm
                meta = records[case]["workers"][a]
                calls = meta["exact_frontend_at" if k == 201 else "frontend"]
                key = name + a
                d = lab / "seats" / seat
                text = (
                    (d / "answer.md").read_text(encoding="utf-8-sig")
                    if meta["submitted"]
                    else None
                )
                note = reviewed(key, text, obs)
                result = {"delivery": calls, **note}
                if eligible(note, calls, agreement):
                    result["decision"] = ep.screen(
                        events, obs["requests"], note["end_ms"]
                    )["decision"]
                if key == "233FV08B":
                    result["alternate"] = alternate(text, events, obs["since"])
                need(key not in table)
                table[key] = result
    need(table.keys() == REVIEW.keys() and len(scenes) == 6)
    return {"scenes": scenes, "table": table}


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
