"""R196. Apply the general review to HolmesGPT without leaking the observation metadata."""

import re
from random import Random

from scripts import history_holmes as archive_check
from scripts import history_specific as task
from triage import holmes_io as io

h, require, SHAPE = task.h, task.require, task.SHAPE
SEED = 2026123196
ARM = "open"
STAMP = re.compile(
    r"The current UTC date and time are [^\r\n]{1,64}?\. The current UTC timestamp in seconds is \d+\."
)
EXCLUDED = {"FL03-r2", "FL04-r1", "FL06-r3", "FL07-r1", "FV08-r3"}


def roster():
    return sorted(
        f"{c}-r{i}"
        for cases in archive_check.BATCHES.values()
        for c in cases
        for i in (1, 2, 3)
    )


def design():
    rng = Random(SEED)
    jobs = []
    for rep in (1, 2):
        slots = [k for k in roster() if k not in EXCLUDED]
        rng.shuffle(slots)
        jobs.extend((s, ARM, rep) for s in slots)
    return {f"{i:03}": v for i, v in enumerate(jobs, 1)}


def extract(data):
    require(archive_check.inspect(data)["prose"])
    (user,) = [m["content"] for m in io.history(data) if m["role"] == "user"]
    stamps = STAMP.findall(user[len(data["prompt"]) :])
    require(len(stamps) == 1)
    answer = data["result"]
    record, state = io.diagnosis_block(answer)
    require(state == "complete")
    return {
        "ticket": data["prompt"] + "\n" + stamps[0],
        "body": task.first.screen.strip_decision(answer),
        "list": record["root_causes"],
    }


def archive(root=archive_check.ROOT):
    verified = archive_check.archive(root)
    require({k for k, v in verified.items() if not v["prose"]} == EXCLUDED)
    papers = {}
    for batch, cases in archive_check.BATCHES.items():
        for k in roster():
            if k in EXCLUDED or not k.startswith(cases):
                continue
            p = extract(io.read_response(root / batch / (k + ".json")))
            msg = prompt(p, ARM)
            require(
                not re.search(
                    r"\bF[TLV]\d{2}\b|HolmesGPT|deepseek|results[/\\]holmes_batch|[A-Z]:\\\\Users\\\\",
                    msg,
                    re.IGNORECASE,
                )
            )
            require(not task.first.screen.old.BLIND.search(msg))
            papers[k] = p
    require(set(papers) == set(roster()) - EXCLUDED)
    return papers


def prompt(p, arm):
    require(arm == ARM)
    return task.prompt(p, arm)


def inspect(p, arm, result):
    require(arm == ARM)
    return task.inspect(p, arm, result)
