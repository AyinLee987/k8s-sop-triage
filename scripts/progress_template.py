"""R371. Bind the original Sol CLI runner, fixtures and randomized public-message protocol."""

import importlib.util
import secrets
import sys
from pathlib import Path
from random import Random

from scripts import progress_fixture as server
from scripts import receipt_audit as prior

h, need = prior.h, prior.need
DOC = prior.previous.archived.DOC.with_name("PROGRESS_FIXTURES.json")
DIGEST = "4eedaaa815a1b30a76a63abfbde1d2559f70741332d6b47b1e48ab4b6cdf61e1"
FOLDER = "progress371"
SEED = 202612371
SCENES = ("timing", "metric")
DRIVER_FILES = ("worker.py", "driver.py")


def order():
    pairs = [[k, a] for k in SCENES for a in ("B", "C")]
    Random(SEED).shuffle(pairs)
    return pairs


def scripts(root):
    earlier = root / prior.FOLDER
    prior.receipt(earlier)
    body = {name: (earlier / name).read_bytes() for name in DRIVER_FILES}
    body["bridge.py"] = Path(server.__file__).read_text(encoding="utf8").encode()
    return body


def binding(root):
    folder = root / FOLDER
    files = scripts(root)
    need({p.name: p.read_bytes() for p in folder.glob("*.py")} == files)
    seats = h.get(folder / "order.json")
    need(len(set(seats)) == len(seats) == 4)
    jobs = []
    data = set()
    seen = set()
    for seat, (scene, arm) in zip(seats, order(), strict=True):
        need(len(seat) == 16 and all(c in "0123456789abcdef" for c in seat))
        config = h.get(folder / "seats" / seat / "sample.json")
        need((config["scene"], config["arm"]) == (scene, arm))
        page = server.payload(config)
        code = config["id"]
        need(
            code not in seen
            and code not in server.TASK + page
            and config["pod"] not in server.TASK
        )
        seen.add(code)
        data.add(server.sha(page))
        jobs.append(
            {
                "scene": scene,
                "arm": arm,
                "input": h.digest(config),
                "page": server.sha(page),
                "notice": server.sha(server.notice(config)),
            }
        )
    need(len(data) == 2 and h.EXECUTOR == "gpt-6.2-sol")
    return {
        "runner": {
            name: server.sha(content.decode()) for name, content in files.items()
        },
        "task": server.sha(server.TASK),
        "tool": h.digest(server.TOOL),
        "jobs": jobs,
        "model": h.EXECUTOR,
        "effort": "high",
        "timeout": 180,
    }


def prepare(root):
    folder = root / FOLDER
    folder.mkdir()
    for name, content in scripts(root).items():
        with (folder / name).open("xb") as f:
            f.write(content)
    samples = {
        k: {
            "pod": "paymentservice-"
            + secrets.token_hex(5)
            + "-"
            + secrets.token_hex(3),
            "ms": secrets.randbelow(80) + 11,
        }
        for k in SCENES
    }
    keys = []
    for scene, arm in order():
        key = secrets.token_hex(8)
        seat = folder / "seats" / key
        seat.mkdir(parents=True)
        config = {
            "scene": scene,
            "arm": arm,
            "id": secrets.token_hex(8),
            **samples[scene],
        }
        h.put(seat / "sample.json", config)
        keys.append(key)
    h.put(folder / "order.json", keys)
    return binding(root)


def verified():
    lock = h.get(DOC)
    need(h.digest(lock) == DIGEST and lock["task"] == server.sha(server.TASK))
    need(lock["tool"] == h.digest(server.TOOL))
    need([[r["scene"], r["arm"]] for r in lock["jobs"]] == order())
    return lock


def run(root):
    """Start each fresh isolated seat once. Keep only public progress, final and usage."""
    folder = root / FOLDER
    need(binding(root) == verified() and not (folder / "started").exists())
    path = folder / "driver.py"
    spec = importlib.util.spec_from_file_location("progress371_driver", path)
    driver = importlib.util.module_from_spec(spec)
    need("worker" not in sys.modules)
    sys.path.insert(0, str(folder))
    try:
        spec.loader.exec_module(driver)
    finally:
        sys.path.pop(0)
    need(driver.lab == folder)
    (folder / "started").touch(exist_ok=False)
    for j, key in enumerate(h.get(folder / "order.json"), 1):
        seat = folder / "seats" / key
        need(not (seat / "workspace").exists())
        answer, info = driver.run(h.EXECUTOR, key, server.TASK, seat, 180)
        if answer is not None:
            h.safe(answer)
            h.put(seat / "final.json", answer)
        need(
            sum(p.stat().st_size for p in folder.rglob("*") if p.is_file())
            < 64 * 1024**2
        )
        print(
            j,
            info["returncode"],
            info["queries"],
            info["timeout"],
            bool(answer),
            flush=True,
        )
