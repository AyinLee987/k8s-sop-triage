"""R258. Check a public last-completion claim without using later report figures."""

from __future__ import annotations

import re
from pathlib import Path

from scripts import handoff_window_match as m
from scripts import history_progress as progress

h, need = m.h, m.need
DOC = m.DOC.with_name("HANDOFF_ENDPOINT.json")
DIGEST = "1a881a66955d6fc5ed18fc1664e3dbe04e52fe841febca8eb0a96175973ca32b"


def endpoint(events, n, clock, nearest, end):
    """Every compatible rank in this order. Count bounds also cover clock inversions."""
    need(1 <= n <= len(events) and end >= 0)
    low = end * m.MS - (m.MS // 2 if nearest else 0)
    high = low + m.MS
    stamps = [r[clock] for r in events]
    return {
        "before": sum(t < low for t in stamps),
        "through": sum(t < high for t in stamps),
        "ranks": [i for i, t in enumerate(stamps, 1) if low <= t < high],
        "nth_ns": stamps[n - 1],
        "ok": low <= stamps[n - 1] < high,
    }


def claim(line, start):
    # Only explicit last-completion timestamps in the original, signed sentence.
    clean = line.replace("**", "")
    need(start[11:19] in clean and "511" in clean)
    found = re.findall(r"(?:末条为|最后一笔完成于) *(\d\d:\d\d:\d\d\.\d{3})\b", clean)
    if not found:
        need(not re.search(r"\d\d:\d\d:\d\d\.", clean))
        return None
    (tok,) = found
    return (
        m.front.timestamp_ns(start[:11] + tok + "Z") - m.front.timestamp_ns(start)
    ) // m.MS


def lanes(rows):
    for c, name in enumerate(("container", "application")):
        for order, series in (
            ("file", rows),
            ("time", sorted(rows, key=lambda x: x[c])),
        ):
            for nearest in (False, True):
                yield (
                    "_".join([name, order, "round" if nearest else "floor"]),
                    c,
                    series,
                    nearest,
                )


def screen(rows, n, end):
    if end is None:
        return {"decision": "unknown", "checks": {}}
    table = {
        key: endpoint([r for r in seq if r[c] >= 0], n, c, nearest, end)
        for key, c, seq, nearest in lanes(rows)
    }
    return {
        "decision": "possible" if any(v["ok"] for v in table.values()) else "conflict",
        "checks": table,
    }


def reconstruction(rows, n, targets):
    """Retrospective corroboration, not input to screen()."""
    ref = [r for r in rows if r.container >= 0][:n]
    need(len(ref) == n and len({r.offset for r in rows}) == len(rows))
    reference = {r.offset for r in ref}
    out = {a: {"lanes": {}, "sets": []} for a in targets}
    seen = {a: {} for a in targets}
    for name, c, seq, nearest in lanes(rows):
        pivot = next(i for i, r in enumerate(seq) if r[c] >= 0)
        # Filter by counts and profile only. Timestamp uses the same lane throughout.
        matches = m.find(
            seq, n, pivot, {a: (b, p, None) for a, (b, p, _) in targets.items()}
        )
        for a, (_, _, end) in targets.items():
            indices = []
            for d in matches[a]["quantiles"]:
                first = pivot + d
                group = seq[first : first + n]
                if (
                    end is not None
                    and (group[-1][c] + (m.MS // 2 if nearest else 0)) // m.MS != end
                ):
                    continue
                ids = frozenset(r.offset for r in group)
                if ids not in seen[a]:
                    seen[a][ids] = len(seen[a])
                    out[a]["sets"].append(
                        {
                            "outside": len(ids - reference),
                            "omitted": len(reference - ids),
                            "before_start": sum(r.container < 0 for r in group),
                        }
                    )
                indices.append([d, seen[a][ids]])
            out[a]["lanes"][name] = indices
    return out


def public_notes(root, positions):
    pos, stage = progress.setup(root)
    need(h.digest([pos, stage.seal()]) == progress.SIGN)
    reviewed = {
        "A": ["plan", "checking", "matches", "slow"],
        "B": ["plan", "volume", "p90_difference"],
        "C": ["plan", "matches", "slow"],
    }
    result = {a: [] for a in positions}
    for key, (s, i, r) in stage.jobs.items():
        if not s.startswith("N") or r != 1:
            continue
        case, a = progress.grade.identities()[s[1:]]
        if case != "FV08":
            continue
        note = stage.prompts[key].removeprefix(progress.REQUEST + "\n\n公开进度消息\n")
        need(not re.search(r"\b\d\d:\d\d:\d\d\.\d", note))
        label = reviewed[a][i - 1]
        if label == "p90_difference":
            need("P90 为 59 毫秒，工单为 63 毫秒" in note)
        elif label == "volume":
            need("511 个请求和 3 个慢请求" in note)
        elif label == "matches":
            need("511" in note and "工单" in note)
        before, after, uncertain = pos[s][i - 1]
        result[a].append([i, label, before, after, uncertain])
    for a, v in result.items():
        v.sort()
        need([x[1] for x in v] == reviewed[a])
    return result


def recover(root):
    obs, raw, _, texts, positions = m.source(root)
    start = obs["since"]
    n = obs["requests"]
    rows = m.read_events(raw, m.front.timestamp_ns(start))
    notes = public_notes(root, positions)
    ends = {a: claim(t.splitlines()[2], start) for a, t in texts.items()}
    screening = {a: screen(rows, n, end) for a, end in ends.items()}
    targets = {a: m.parse(t, a, start) for a, t in texts.items()}
    need(ends == {a: v[2] for a, v in targets.items()})
    need(positions == m.check()["positions"] and n == 511)
    return {
        "delivery": positions,
        "notes": notes,
        "ends_ms": ends,
        "screen": screening,
        "retrospective": reconstruction(rows, n, targets),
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
