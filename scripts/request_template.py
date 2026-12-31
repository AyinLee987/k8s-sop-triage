"""R373. Seal all inputs and start each isolated Sol run at most once."""

import importlib.util
import secrets
import sys
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from scripts import progress_template as prior
from scripts import request_lookup as task

h, need = prior.h, prior.need
FOLDER = "lookup373"
DOC = prior.DOC.with_name("REQUEST_INPUT.json")
DIGEST = "505c1b2aa28c2e82c8371d705d2af874444809c82f18d4d8978a8f6bbcce0fa8"


def files(root):
    old = prior.binding(root)
    need(old == prior.verified())
    body = {
        name: (root / prior.FOLDER / name).read_bytes() for name in prior.DRIVER_FILES
    }
    body["wire.py"] = (root / prior.FOLDER / "bridge.py").read_bytes()
    body["bridge.py"] = Path(task.bridge.__file__).read_text(encoding="utf8").encode()
    return body


def binding(root):
    folder = root / FOLDER
    data = files(root)
    need({p.name: p.read_bytes() for p in folder.glob("*.py")} == data)
    seats = h.get(folder / "order.json")
    need(len(set(seats)) == len(seats) == len(task.order()))
    need(h.get(folder / "format.json") == task.SHAPE)
    for key, (scene, arm) in zip(seats, task.order(), strict=True):
        need(len(key) == 16 and all(c in "0123456789abcdef" for c in key))
        need(
            h.get(folder / "seats" / key / "sample.json")
            == task.build(scene, arm)["lookup"]
        )
    return {
        **task.manifest(),
        "scripts": {k: task.bridge.sha(v.decode()) for k, v in data.items()},
    }


def prepare(root):
    folder = root / FOLDER
    folder.mkdir()
    for name, body in files(root).items():
        with (folder / name).open("xb") as out:
            out.write(body)
    keys = []
    for scene, arm in task.order():
        key = secrets.token_hex(8)
        seat = folder / "seats" / key
        seat.mkdir(parents=True)
        data = task.build(scene, arm)["lookup"]
        h.safe(h.encode(data))
        h.put(seat / "sample.json", data)
        keys.append(key)
    h.put(folder / "order.json", keys)
    h.put(folder / "format.json", task.SHAPE)
    return binding(root)


def verified():
    lock = h.get(DOC)
    need(h.digest(lock) == DIGEST)
    need({k: v for k, v in lock.items() if k != "scripts"} == task.manifest())
    need(
        lock["scripts"]["bridge.py"]
        == task.bridge.sha(Path(task.bridge.__file__).read_text(encoding="utf8"))
    )
    return lock


def run(root):
    folder = root / FOLDER
    need(binding(root) == verified() and not (folder / "started").exists())
    need(h.EXECUTOR == "gpt-6.2-sol")
    path = folder / "driver.py"
    spec = importlib.util.spec_from_file_location("request373_driver", path)
    driver = importlib.util.module_from_spec(spec)
    need("worker" not in sys.modules)
    sys.path.insert(0, str(folder))
    try:
        spec.loader.exec_module(driver)
    finally:
        sys.path.pop(0)
    need(driver.lab == folder)
    (folder / "started").touch(exist_ok=False)

    def one(item):
        n, key = item
        seat = folder / "seats" / key
        need(not (seat / "workspace").exists())
        answer, info = driver.run(
            h.EXECUTOR, key, task.bridge.TASK, seat, 180, schema=folder / "format.json"
        )
        if answer is not None:
            h.safe(answer)
            h.put(seat / "final.json", answer)
        print(
            n,
            info["returncode"],
            info["queries"],
            info["timeout"],
            bool(answer),
            flush=True,
        )
        return (
            not info["timeout"]
            and info["returncode"] == 0
            and not info["issues"]
            and not info["other"]
        )

    order = list(enumerate(h.get(folder / "order.json"), 1))
    with ThreadPoolExecutor(max_workers=2) as pool:
        for i in range(0, len(order), 2):
            clean = list(pool.map(one, order[i : i + 2]))
            need(
                sum(p.stat().st_size for p in folder.rglob("*") if p.is_file())
                < 128 * 1024**2
            )
            if not all(clean):
                print("client failure, stop further launches", flush=True)
                break
