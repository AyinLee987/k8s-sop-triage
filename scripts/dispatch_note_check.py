"""Check public CLI calls against the independent receipt ledger before counting progress."""

import argparse
import csv
import sys
from pathlib import Path

from scripts import dispatch_note_run as run
from scripts.dispatch_note_capture import require
from triage import dispatch_note_reader as reader

COLUMNS = (
    "session",
    "task",
    "prompted",
    "calls",
    "initial",
    "prior_note",
    "after_first",
    "note",
    "period1",
    "period2",
    "separate",
    "seconds",
    "tokens",
    "cached",
)


def check(events, ledger):
    current = None
    active = None
    issued = []
    posters = []
    completed = []
    finish = None
    usage = None
    for i, e in enumerate(events):
        if e["type"] == "turn.completed":
            require(usage is None and i == len(events) - 1)
            usage = e["usage"]
            continue
        require(e["type"] in {"item.started", "item.completed"} and finish is None)
        start = e["type"] == "item.started"
        uid = e["id"]
        if e["kind"] == "tool_call":
            require(e["tool"] == "exec")
            if start:
                require(current is None)
                current = uid
            else:
                require(current == uid and active is None)
                current = None
        elif e["kind"] == "agent_message":
            if start:
                continue
            if e["phase"] == "final_answer":
                finish = e["text"]
            else:
                require(e["phase"] == "commentary")
                posters.append((i, e["text"]))
        elif e["kind"] == "mcp_tool_call":
            if start:
                require(
                    current is not None
                    and active is None
                    and e["status"] == "in_progress"
                )
                active = (uid, current, e["args"])
                issued.append((i, current, e["args"]))
            else:
                require(
                    active == (uid, current, e["args"]) and e["status"] == "completed"
                )
                require(len(completed) < len(ledger))
                row = ledger[len(completed)]
                require(
                    row["ok"]
                    and e["body"] == [row["text"]]
                    and row["arguments"] == e["args"]
                )
                completed.append(i)
                active = None
        else:
            raise ValueError("unreviewed event")
    require(active is current is None and finish and usage)
    require(2 <= len(completed) == len(issued) == len(ledger) <= reader.LIMIT)
    (_, driver1, arg1), (second, driver2, arg2) = issued[:2]
    prior = sum(i < issued[0][0] for i, _ in posters)
    between = [note for i, note in posters if completed[0] < i < second]
    pending = arg2.get("handoff", "")
    info = (
        len(ledger),
        prior,
        int("handoff" in arg1),
        len(between),
        int(bool(pending)),
        arg1["period"],
        arg2["period"],
        int(driver1 != driver2),
    )
    return info, usage


def one(folder, task, prompted, config, prompt):
    require(
        run.h.get(folder / "source.json") == config and config["prompted"] is prompted
    )
    state = run.h.get(folder / "public.json")
    require(state["status"] == 0)
    require(state["input"] == run.h.digest([prompt, config, run.cli(folder.resolve())]))
    ledger = reader._history(folder, config)
    info, u = check(state["events"], ledger)
    return (
        folder.name,
        task,
        int(prompted),
        *info,
        state["elapsed"],
        u["input_tokens"] + u["output_tokens"],
        u["cached_input_tokens"],
    )


def emit(root):
    writer = csv.writer(sys.stdout, lineterminator="\n")
    writer.writerow(COLUMNS)
    for i, (task, prompted) in enumerate(run.ORDER, 1):
        config = {"pages": run.pages(root, task), "prompted": prompted}
        writer.writerow(
            one(
                root / str(i),
                task,
                prompted,
                config,
                run.WORK.format(route=run.NAMES[task]),
            )
        )


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("root", type=Path)
    emit(parser.parse_args().root)
