"""R176. Frozen blinded evidence checks and independent first-action reports."""

from collections import Counter
from random import Random

from scripts import crossed_rpc_views as cards

h = cards.h
rpc = cards.rpc
r = cards.replay
require = rpc.require
ROUNDS = ("read1", "read2", "act")
TASKS = range(1, 11)


def schedules(seed):
    require(type(seed) is int and 0 <= seed < 2**53)
    rng = Random(seed)
    keys = [rng.randrange(2**53) for _ in TASKS]
    order = {}
    for phase in ROUNDS:
        group = [[i, v, keys[i - 1]] for i in TASKS for v in cards.VIEWS]
        rng.shuffle(group)
        order[phase] = group
    return order


def packet(items, job, phase):
    number, version, key = job
    require(number in TASKS and version in cards.VIEWS and phase in ROUNDS)
    item = items[number - 1]
    require(number == item["index"])
    review = phase != "act"
    msg = cards.prompt(cards.view(item, version, key), review)
    schema = cards.fields(review)
    model = h.EDITOR if review else h.EXECUTOR
    return msg, schema, model


def check_result(schema, decision):
    require(type(decision) is dict and decision.keys() == schema["properties"].keys())
    for k, x in decision.items():
        spec = schema["properties"][k]
        if spec["type"] == "boolean":
            require(type(x) is bool)
        else:
            require(type(x) is str and bool(x.strip()))
            if "enum" in spec:
                require(x in spec["enum"])
            h.safe(x)


def verify(folder, msg, schema, model):
    require(model in (h.EDITOR, h.EXECUTOR))
    expected = h.digest([model, msg, schema, None])
    item = h.get(folder / "session.json")
    require(item["model"] == model and item["effort"] == "high" and not item["reads"])
    require(
        h.get(folder / "input.json")
        == {"model": model, "prompt": msg, "input_hash": expected}
    )
    require(item["input_hash"] == expected and h.get(folder / "schema.json") == schema)
    decoded = h.decode((folder / "events.jsonl").read_bytes(), folder, False)
    require(all(item[k] == v for k, v in decoded.items()))
    check_result(schema, item["result"])
    return item


def release(items):
    checks = r.summarize(items)
    require(checks["release"])
    return checks


def receipts(base, phase, items, schedule):
    require(phase in ROUNDS)
    reports = []
    for pos, job in enumerate(schedule[phase], 1):
        msg, schema, model = packet(items, job, phase)
        folder = base / phase / f"s{pos:02d}"
        entry = verify(folder, msg, schema, model)
        reports.append(
            {
                "task": job[:2],
                "input": entry["input_hash"],
                "answer": h.digest(entry["result"]),
            }
        )
    return reports


def lock_readers(base, items, seed):
    release(items)
    schedule = schedules(seed)
    groups = [receipts(base, phase, items, schedule) for phase in ROUNDS[:2]]
    require(
        Counter(v["input"] for v in groups[0]) == Counter(v["input"] for v in groups[1])
    )
    require(len({v["input"] for v in groups[0]}) == 30)
    return {
        "observations": h.digest(items),
        "schedule": h.digest(schedule),
        "reviews": h.digest(groups),
    }
