"""R416. Match frozen clock-minute suggestions to later-supplied event labels."""

from collections import defaultdict

START, END, WIDTH = 20, 360, 15
VIEWS = ("now", "history")


def _groups(slots):
    summaries = {}
    for group in ("close", "other", "unlabelled"):
        rows = {k: row for k, row in slots.items() if group in row["groups"]}
        added = sorted(
            k for k, row in rows.items() if row["history"] and not row["now"]
        )
        full = {k for k, row in rows.items() if not row["gap"]}
        summaries[group] = {
            "n": len(rows),
            "full": len(full),
            **{v: sum(bool(row[v]) for row in rows.values()) for v in VIEWS},
            "added": added,
            "added_rate": len(added) / len(rows) if rows else None,
            "full_rate": len(full.intersection(added)) / len(full) if full else None,
        }
    return summaries


def _event(event, day, slot):
    minute = event["minute"]
    db = event["component"] if event["reason"] == "db close" else None
    stop = minute + WIDTH
    episodes = sorted(day["episodes"])
    already = [r for r in episodes if r[0] <= minute <= r[1]]
    started = [r for r in episodes if minute < r[0] <= stop]
    right = [r for r in started if r[2] == db]
    gaps = sorted(t for t in day["missing"] if minute < t <= stop)
    tick = slot["tick"] if slot else None
    visible = {v: slot[v] if slot else None for v in VIEWS}
    hits = [v for v, row in visible.items() if row and row[0] > minute and row[2] == db]
    wrong = [v for v, row in visible.items() if db and row and row[2] != db]
    before = [r for r in right if tick is not None and r[0] <= tick]
    return {
        **event,
        "handoff": tick,
        "mixed": bool(slot and len(slot["events"]) > 1),
        "early": minute < START,
        "truncated": stop > END,
        "missing": gaps,
        "handoff_gap": slot["gap"] if slot else None,
        "already": already,
        "started": started,
        "first_correct": right[0][0] if right else None,
        "first_wrong": next((r[0] for r in started if db and r[2] != db), None),
        **visible,
        "past": bool(visible["history"] and visible["history"][1] < tick),
        "hit": hits,
        "wrong_db": wrong,
        "after_handoff": bool(right and tick is not None and not before),
        "cleared": bool(before and any(before[-1][1] < t <= tick for t in gaps)),
        "overwritten": bool(
            before and "history" in wrong and visible["history"][0] > before[-1][1]
        ),
    }


def score(days, events):
    """Score one window length. Event opportunities and handoff burdens have distinct units."""
    by_day = defaultdict(list)
    for key, event in sorted(events.items()):
        if event["day"] not in days:
            raise ValueError("R416 event day absent")
        by_day[event["day"]].append(key)
    slots, daily, records = {}, {}, {}
    for date, day in sorted(days.items()):
        ids = by_day[date]
        assigned, local = {}, {}
        for key, views in day["handoffs"].items():
            tick = int(key)
            left = tick - WIDTH
            members = [k for k in ids if left < events[k]["minute"] <= tick]
            # Mixed handoffs count once in each affected group, never as controls.
            tags = {
                "close" if events[k]["reason"] == "db close" else "other"
                for k in members
            }
            gaps = [t for t in day["missing"] if left < t <= tick]
            for v in VIEWS:
                row = views[v]
                if row and (
                    not left < row[1] <= tick
                    or row[0] > row[1]
                    or (v == "now" and row[1] != tick)
                    or any(t >= row[1] for t in gaps)
                ):
                    raise ValueError("R416 stale or unobservable suggestion")
            slot = {
                **views,
                "tick": tick,
                "events": members,
                "groups": tags or {"unlabelled"},
                "gap": bool(gaps),
            }
            local[f"{date}/{tick:03}"] = slot
            for k in members:
                if k in assigned:
                    raise ValueError("overlapping R416 handoffs")
                assigned[k] = slot
        for k in ids:
            records[k] = _event(events[k], day, assigned.get(k))
        daily[date] = {
            "episodes": len(day["episodes"]),
            "minutes": sum(end - start + 1 for start, end, _ in day["episodes"]),
            "missing": len(day["missing"]),
            "events": ids,
            "mixed": sorted(r["tick"] for r in local.values() if len(r["events"]) > 1),
            "groups": _groups(local),
        }
        slots.update(local)

    close = {k for k, r in records.items() if r["reason"] == "db close"}
    hits = {v: {k for k in close if v in records[k]["hit"]} for v in VIEWS}
    wrong = {v: {k for k in close if v in records[k]["wrong_db"]} for v in VIEWS}
    target = {
        "ids": sorted(close),
        **{
            flag: sorted(k for k in close if records[k][flag])
            for flag in (
                "early",
                "truncated",
                "overwritten",
                "cleared",
                "after_handoff",
            )
        },
        "new_correct": sorted(
            k for k in close if records[k]["first_correct"] is not None
        ),
        "new_wrong": sorted(k for k in close if records[k]["first_wrong"] is not None),
        "already": sorted(k for k in close if records[k]["already"]),
        **{v: sorted(hits[v]) for v in VIEWS},
        "gain": sorted(hits["history"] - hits["now"]),
        "loss": sorted(hits["now"] - hits["history"]),
        "wrong_db": {v: sorted(wrong[v]) for v in VIEWS},
        "added_wrong_db": sorted(wrong["history"] - wrong["now"]),
    }
    by_reason = {}
    for reason in sorted({r["reason"] for r in records.values()}):
        batch = [r for r in records.values() if r["reason"] == reason]
        by_reason[reason] = {
            "n": len(batch),
            "matched": sum(r["handoff"] is not None for r in batch),
            "new": sum(bool(r["started"]) for r in batch),
            **{v: sum(bool(r[v]) for r in batch) for v in VIEWS},
        }
    groups = _groups(slots)
    unlabelled = groups["unlabelled"]
    gate = {
        "gain": bool(target["gain"]),
        "no_loss": not target["loss"],
        "no_wrong_db": not target["added_wrong_db"],
        "no_other": not groups["other"]["added"],
        "budget": unlabelled["n"] > 0
        and len(unlabelled["added"]) * 20 <= unlabelled["n"],
    }
    return {
        "days": daily,
        "episodes": sum(r["episodes"] for r in daily.values()),
        "minutes": sum(r["minutes"] for r in daily.values()),
        "missing": sum(r["missing"] for r in daily.values()),
        "events": records,
        "unmatched": sorted(k for k, row in records.items() if row["handoff"] is None),
        "groups": groups,
        "by_reason": by_reason,
        "close": target,
        "gate": gate,
        "passed": all(gate.values()),
    }
