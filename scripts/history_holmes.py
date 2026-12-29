"""R194. Offline compatibility check for the original HolmesGPT V4 records."""

import re
from collections import Counter
from datetime import datetime
from pathlib import Path

from scripts import history_first as first
from scripts import secondary_audit
from triage import holmes_io as io

ROOT = Path(__file__).resolve().parents[1] / "results" / "holmes_batch"
BATCHES = {
    "v4-learn-S0": tuple(f"FL{i:02}" for i in (2, 3, 4, 5, 6, 7, 9, 10)),
    "v4-pilot-cpu": ("FL01", "FV01"),
    "v4-pilot-cpu2": ("FL08", "FV02", "FV07", "FV08"),
}
CLOCK = re.compile(r"The current UTC timestamp in seconds is (\d+)\.")
DURATION = re.compile(r"监控看到的用户侧情况：最近 (\d+) 秒")
require = first.require


def timing(data, messages):
    from scripts.holmes_pilot import FORMAT_V4

    question = data["prompt"]
    users = [m["content"] for m in messages if m["role"] == "user"]
    require(len(users) == 1 and users[0].startswith(question))
    require(question.count(FORMAT_V4) == 1)
    before = data["before"]
    since = before["since"]
    start = datetime.strptime(since, "%Y-%m-%dT%H:%M:%S%z")
    require(since.endswith("Z"))
    durations = DURATION.findall(question)
    require(len(durations) == 1 and int(durations[0]) == before["seconds"])
    timestamps = CLOCK.findall(users[0][len(question) :])
    require(len(timestamps) == 1)
    earlier_log = any(
        since in str(m.get("content", "")) for m in messages if m["role"] == "tool"
    )
    # A matching log second does not establish the start of the observation.
    return {
        "offset": int(timestamps[0]) - int(start.timestamp()) - int(durations[0]),
        "absolute": bool(re.search(r"\d{1,2}:\d\d|\d{10}|\d{4}-\d\d-\d\d", question)),
        "shown": since[11:19] in users[0],
        "answer": since[11:19] in data["result"],
        "tool": earlier_log,
    }


def inspect(data):
    require(io.problem(data) is None and data["prompt_version"] == "v4")
    msgs = io.history(data)
    text = data["result"].strip()
    require(
        msgs and msgs[-1]["role"] == "assistant" and msgs[-1]["content"].strip() == text
    )
    fields = timing(data, msgs)
    obj, state = io.diagnosis_block(text)
    if state != "complete":
        return {**fields, "state": state, "prose": False, "items": []}
    try:
        prose = bool(first.screen.strip_decision(text))
    except ValueError:
        prose = False
    causes = obj["root_causes"]
    require(
        type(causes) is list
        and all(x["role"] in ("primary", "secondary") for x in causes)
    )
    items = [
        [i, secondary_audit.rule(x["explains"])]
        for i, x in enumerate(causes, 1)
        if x["role"] == "secondary"
    ]
    return {**fields, "state": state, "prose": prose, "items": items}


def archive(root=ROOT):
    out = {}
    for batch, cases in BATCHES.items():
        for case in cases:
            for rep in (1, 2, 3):
                key = f"{case}-r{rep}"
                file = root / batch / (key + ".json")
                require(file.resolve() == file and file.is_file() and key not in out)
                out[key] = inspect(io.read_response(file))
    require(len(out) == 42)
    return out


def summary(group):
    rows = list(group.values())
    return {
        "n": len(group),
        "states": dict(Counter(r["state"] for r in rows)),
        **{
            k: sum(r[k] for r in rows)
            for k in ("absolute", "shown", "answer", "tool", "prose")
        },
        "offset": dict(Counter(r["offset"] for r in rows)),
        "with_secondary": sum(bool(r["items"]) for r in rows),
        "cases": len({k.split("-")[0] for k, v in group.items() if v["items"]}),
        "items": sum(len(r["items"]) for r in rows),
        "literal": sum(z for r in rows for _, z in r["items"]),
    }


def read(root=ROOT):
    trials = archive(root)
    return {
        name: summary({k: r for k, r in trials.items() if k.startswith(cases)})
        for name, cases in (
            ("formal", BATCHES["v4-learn-S0"]),
            ("pilot", BATCHES["v4-pilot-cpu"] + BATCHES["v4-pilot-cpu2"]),
        )
    }


if __name__ == "__main__":
    print(first.h.encode(read()))
