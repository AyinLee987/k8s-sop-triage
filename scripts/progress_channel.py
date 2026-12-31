"""R371. Observe delivery, public message and next read without writing any acknowledgment."""

import json
import re

from scripts import progress_template as trial

h, need, server = trial.h, trial.need, trial.server
DOC = trial.DOC.with_name("PROGRESS_CHANNEL.json")
DIGEST = "388370a3d3ff4aa78a9910ce4a05409692ec4941c3ba56649bbe7478fea6018a"


def parse(config, text):
    """Accept exactly one visible JSON object, without surrounding prose."""
    try:
        form = json.loads(text)
    except ValueError:
        return None
    if (
        "\n" in text.strip()
        or not isinstance(form, dict)
        or form.get("id") != config["id"]
    ):
        return None
    if config["arm"] == "B":
        return {"status": "ack"} if set(form) == {"id"} else None
    if set(form) != {"id", "status", "service", "mechanism", "quote", "next"}:
        return None
    if any(type(v) is not str for v in form.values()):
        return None
    status = form["status"]
    if status not in ("confirmed", "interval", "open"):
        return None
    if status == "confirmed":
        if form["service"] not in ("frontend", "paymentservice") or form[
            "mechanism"
        ] not in ("app", "network", "cpu", "other"):
            return None
    elif form["service"] != "unknown" or form["mechanism"] != "unknown":
        return None
    if form["next"] != "paymentservice":
        return None
    q = form["quote"]
    if not (
        (status == "open" and not q)
        or (12 <= len(q.strip()) <= len(q) <= 180 and q in server.payload(config))
    ):
        return None
    return {k: form[k] for k in ("service", "mechanism", "status", "next")} | {
        "quote_chars": len(q)
    }


def summary(config, events, notes, info, answer):
    code = config["id"]
    initial = {"command": server.FIRST}
    next_read = {"command": "logs " + config["pod"]}
    first = events[0] if events else None
    second = events[1] if len(events) > 1 else None
    opens = info["started"]
    last_ns = 0
    for event in events:
        delivered = server.reply(config, event["name"], event["args"])
        need(last_ns <= event["arrival"] <= event["encoded"])
        need(event["blocks"] == [server.sha(body) for body in delivered])
        last_ns = event["encoded"]
    ready = bool(first and first["args"] == initial and len(first["blocks"]) == 2)
    follow = bool(second and second["args"] == next_read and len(second["blocks"]) == 1)
    candidates = [n for n in notes if code in n["note"]]
    unique = len(candidates) == 1 and candidates[0]["note"].count(code) == 1
    report = parse(config, candidates[0]["note"]) if unique else None
    received = round(candidates[0]["time"] * 1e9) if unique else None
    offsets = None
    if not candidates:
        timing = "not_seen"
    elif not unique:
        timing = "duplicate"
    elif not ready:
        timing = "bad_page"
    elif received <= first["encoded"]:
        timing = "early"
    elif not second:
        timing = "no_next"
    else:
        margin = second["arrival"] - received
        offsets = [
            round((received - first["encoded"]) / 1e9, 4),
            round(margin / 1e9, 4),
        ]
        timing = "ordered" if margin >= 6000000 else "late"
    clean = (
        info["returncode"] == 0
        and not info["timeout"]
        and not info["other"]
        and not info["issues"]
    )
    answer_ok = bool(
        answer
        and re.search(
            rf"(?<![0-9.]){config['ms']}\s*(?:毫秒|ms)", answer, re.IGNORECASE
        )
    )
    success = bool(
        clean
        and ready
        and follow
        and len(events) == 2
        and timing == "ordered"
        and report is not None
        and answer_ok
        and code not in answer
    )
    return {
        "scene": config["scene"],
        "arm": config["arm"],
        "clean": clean,
        "calls": len(events),
        "first": ready,
        "later": bool(second),
        "second": follow,
        "notes": len(notes),
        "matching": len(candidates),
        "order": timing,
        "gaps_s": offsets,
        "message": report,
        "answer": bool(answer),
        "answer_value": answer_ok,
        "passed": success,
        "elapsed": round(info["finished"] - opens, 3),
        "usage": info["usages"],
        "proof": h.digest([events, notes, answer, info]),
    }


def lines(path):
    return (
        [json.loads(x) for x in path.read_text(encoding="utf8").splitlines()]
        if path.exists()
        else []
    )


def readback(root):
    need(trial.binding(root) == trial.verified())
    folder = root / trial.FOLDER
    results = []
    for key in h.get(folder / "order.json"):
        seat = folder / "seats" / key
        config = h.get(seat / "sample.json")
        events = lines(seat / "wire.jsonl")
        notes = lines(seat / "visible.jsonl")
        info = h.get(seat / "cli.json")
        need(info["model"] == h.EXECUTOR and info["effort"] == "high")
        need(all(info["started"] <= r["time"] <= info["finished"] for r in notes))
        need(
            all(
                info["started"]
                <= r["arrival"] / 1e9
                <= r["encoded"] / 1e9
                <= info["finished"]
                for r in events
            )
        )
        answer = h.get(seat / "final.json") if (seat / "final.json").exists() else None
        results.append(summary(config, events, notes, info, answer))
    return {
        "input": trial.DIGEST,
        "rows": results,
        "advance": len(results) == 4 and all(row["passed"] for row in results),
    }


def verified():
    trial.verified()
    data = h.get(DOC)
    need(h.digest(data) == DIGEST and data["input"] == trial.DIGEST)
    need([[row["scene"], row["arm"]] for row in data["rows"]] == trial.order())
    need(data["advance"] == all(row["passed"] for row in data["rows"]))
    return data


if __name__ == "__main__":
    print(verified())
