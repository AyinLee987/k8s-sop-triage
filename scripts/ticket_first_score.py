"""R405. Score first registrations without filtering tickets by the hidden service."""

from scripts.rank_units_result import read
from scripts.source_disagreement import summarize


def _board(metrics, names):
    rows = [{"name": name, "score": value} for name, value in metrics]
    read(rows)  # Check that the visible metric names are unique.
    ranked = []
    for row in rows:
        service = read([row])["service"]
        ranked.append((service if service in names else None, row["score"]))
    pick = summarize(ranked)["pick"] if ranked else None
    return pick, {s for s, _ in ranked if s is not None}


def score(first, labels, pages, names):
    """Missing observations stay separate. Only selectable errors can open a stage."""
    keys = set(pages)
    eligible = {k for k, page in pages.items() if page["eligible"]}
    if labels.keys() != keys or first.keys() != eligible:
        raise ValueError("R405 ticket sets differ")
    names = set(names)
    truth = {k: row["service"] for k, row in labels.items()}
    valid = {k for k in eligible if first[k] is not None}
    if not all(truth.values()) or any(
        first[k]["service"] not in names or first[k]["dispatch"] not in ("send", "hold")
        for k in valid
    ):
        raise ValueError("invalid label or registration")
    outside = {k for k in keys if truth[k] not in names}
    hit = {k for k in valid if truth[k] == first[k]["service"]}
    send = {k for k in valid if first[k]["dispatch"] == "send"}
    hold = valid - send
    boards = {k: _board(page.get("metrics", []), names) for k, page in pages.items()}
    picks = {k: board[0] for k, board in boards.items()}
    top = {k for k in keys if picks[k] == truth[k]}
    covered = {k for k in keys if truth[k] in boards[k][1]}

    def group(ids):
        wrong = ids - hit
        selectable = wrong - outside
        return {
            "n": len(ids),
            "hit": len(ids & hit),
            "correct": sorted(ids & hit),
            "wrong": sorted(wrong),
            "selectable_wrong": sorted(selectable),
            "services": sorted({truth[k] for k in selectable}),
        }

    def enough(summary):
        return len(summary["selectable_wrong"]) >= 5 and len(summary["services"]) >= 2

    def counts(field):
        out = {}
        for value in sorted({row[field] for row in labels.values()}):
            ids = {k for k in keys if labels[k][field] == value}
            out[value] = {
                "n": len(ids),
                "eligible": len(ids & eligible),
                "valid": len(ids & valid),
                "outside": len(ids & outside),
                "hit": len(ids & hit),
                "send": len(ids & send),
                "send_wrong": len((ids & send) - hit),
                "hold": len(ids & hold),
                "hold_wrong": len((ids & hold) - hit),
            }
        return out

    def metric(ids):
        return {
            "n": len(ids),
            "hit": len(ids & top),
            "coverage": len(ids & covered),
            "missing": sorted(k for k in ids if picks[k] is None),
            "uncovered": sorted(ids - covered),
        }

    selected, willing = group(valid), group(send)
    return {
        "n": len(keys),
        "eligible": len(eligible),
        "valid": len(valid),
        "insufficient": sorted(keys - eligible),
        "missing": sorted(eligible - valid),
        "outside": sorted(outside),
        "all": selected,
        "send": willing,
        "hold": group(hold),
        "by_service": counts("service"),
        "by_fault": counts("fault"),
        "metric": {
            "picks": picks,
            "all": metric(keys),
            "eligible": metric(eligible),
            "valid": metric(valid),
            "win": sorted(hit - top),
            "loss": sorted((top & valid) - hit),
        },
        "advance": enough(selected),
        "send_eligible": enough(willing),
    }
