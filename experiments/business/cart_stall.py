"""R439. Control only child containers created on this test's private internal network.

python -m experiments.business.cart_stall <grpc-wheel> <new-dir> [--formal] [--history | --routes | --overlap]
Keep raw transcripts in the private working directory.
"""

import argparse
import hashlib
import json
import queue
import subprocess
import threading
import time
from pathlib import Path
from random import Random

from experiments.business import cart_deadline as lab
from experiments.business import stall_dual as dual

WORKER = Path(__file__).with_name("cart_stall_worker.py")
docker = lab.docker
PILOT = "HABH"
WINDOWS = "HAHBHBHAHBHAHAHBH"
FORMAL = "".join(arm * 4 for arm in WINDOWS)


def route_windows():
    rng = Random(202701445)
    return "H" + "".join(arm + "H" for _ in range(4) for arm in rng.sample("ABC", 3))


ROUTE_PILOT = "HCBAH"
ROUTE_FORMAL = "".join(arm * 4 for arm in route_windows())


def addresses(**items):
    pairs = {}
    for name, cid in items.items():
        (obj,) = json.loads(docker("inspect", cid))
        (network,) = obj["NetworkSettings"]["Networks"].values()
        ip = network["IPAddress"]
        if (
            not ip
            or ip in pairs.values()
            or obj["Id"] != cid
            or name not in network["Aliases"]
        ):
            raise RuntimeError("missing or duplicate route")
        pairs[name] = ip
    return pairs


def state(cid):
    (obj,) = json.loads(docker("inspect", cid))
    (net,) = obj["NetworkSettings"]["Networks"].values()
    if (
        obj["Id"] != cid
        or not obj["Config"]["Labels"].get(lab.LABEL)
        or not obj["State"]["Running"]
        or net["Gateway"]
        or obj["RestartCount"]
    ):
        raise RuntimeError("unverified test container")
    return obj["State"]["Paused"]


def single(i, arm, targets, reply, expect):
    target = targets.get(arm)
    start = time.perf_counter_ns()
    returned = None
    try:
        if target:
            if docker("pause", target, timeout=8).decode().strip() != target:
                raise RuntimeError("wrong pause target")
            returned = time.perf_counter_ns()
            if not state(target):
                raise RuntimeError("pause not confirmed")
        ready = time.perf_counter_ns()
        reply("OK", i)
        expect("SENT", i)
        sent = time.perf_counter_ns()
        time.sleep(0.240)
        release = time.perf_counter_ns()
    finally:
        if (
            target
            and (returned is not None or state(target))
            and docker("unpause", target, timeout=8).decode().strip() != target
        ):
            raise RuntimeError("wrong unpause target")
    end = time.perf_counter_ns()
    reply("DONE", i)
    if target and state(target):
        raise RuntimeError("not resumed")
    record = {
        "seq": i,
        "arm": arm,
        "confirmed": target is not None,
        "ns": [
            None if t is None else t - start
            for t in [returned, ready, sent, release, end]
        ],
    }
    return record


def supervise(worker, targets, arms, folder):
    """Only the host's fixed schedule selects the target. Never accept IDs over stdio."""
    if not (
        (
            arms in (PILOT, FORMAL, dual.PILOT, dual.FORMAL)
            and set(targets) == {"A", "B"}
        )
        or (arms in (ROUTE_PILOT, ROUTE_FORMAL) and set(targets) == {"A", "B", "C"})
    ):
        raise ValueError("unknown schedule")
    events = queue.Queue(maxsize=16)

    def listen():
        for line in worker.stdout:
            events.put(line)
        events.put(b"")

    threading.Thread(target=listen, daemon=True).start()

    with (
        (folder / "client.jsonl").open("xb") as rows,
        (folder / "controller.jsonl").open("xb") as history,
    ):

        def expect(tag, i):
            if events.get(timeout=24).strip() != f"{tag} {i}".encode():
                raise RuntimeError(f"unexpected worker event at {i}: {tag}")

        def reply(tag, i):
            worker.stdin.write(f"{tag} {i}\n".encode())
            worker.stdin.flush()

        for i, arm in enumerate(arms, 1):
            expect("ARM", i)
            if arms in (dual.PILOT, dual.FORMAL):
                record = dual.control(i, arm, targets, state, docker, reply, expect)
            else:
                record = single(i, arm, targets, reply, expect)
            history.write(json.dumps(record).encode() + b"\n")
            history.flush()
            raw = events.get(timeout=12).strip()
            if not raw.startswith(b"ROW "):
                raise RuntimeError(f"missing sample at {i}")
            sample = json.loads(raw[4:])
            if (sample["row"]["seq"], sample["row"]["arm"]) != (i, arm):
                raise RuntimeError("wrong record")
            rows.write(raw[4:] + b"\n")
            rows.flush()
            print(i, arm, "received", flush=True)
        if events.get(timeout=10) != b"" or worker.wait(timeout=10):
            raise RuntimeError("worker exit")


def prepare(client, wheel, history, overlap=False):
    docker(
        "exec",
        "-i",
        client,
        "python",
        "-I",
        "-c",
        "import io,sys,zipfile;zipfile.ZipFile(io.BytesIO(sys.stdin.buffer.read())).extractall('/tmp/lib')",
        payload=wheel,
    )
    files = [lab.WORKER, WORKER]
    if overlap:
        files.append(WORKER.with_name("stall_health.py"))
    if history:
        files.append(WORKER.with_name("stall_probes.py"))
    for script in files:
        docker(
            "exec",
            "-i",
            client,
            "python",
            "-I",
            "-c",
            "import sys;open(sys.argv[1],'xb').write(sys.stdin.buffer.read())",
            "/tmp/" + script.name,
            payload=script.read_bytes(),
        )


def collect(wheel, folder, formal=False, history=False, routes=False, overlap=False):
    if sum([history, routes, overlap]) > 1:
        raise ValueError("pick a single experiment")
    if overlap:
        from scripts import stall_concurrent as score
    elif routes:
        from scripts import stall_routes as score
    elif history:
        from scripts import stall_history as score
    else:
        from scripts import cart_stall_result as score

    if formal:
        pilot = score.collect(folder.parent / "smoke")
        if not pilot["quality"] or (overlap and not pilot["independent"]):
            raise RuntimeError("pilot not clean")
    data = wheel.read_bytes()
    if len(data) != 5910666 or hashlib.sha256(data).hexdigest() != lab.WHEEL:
        raise ValueError("wrong wheel")
    arms = FORMAL if formal else PILOT
    if routes:
        arms = ROUTE_FORMAL if formal else ROUTE_PILOT
    if overlap:
        arms = dual.FORMAL if formal else dual.PILOT
    folder.mkdir()
    with lab.isolated() as create:
        redis = create(
            "redis",
            lab.REDIS,
            "--tmpfs",
            "/data:rw,noexec,nodev,size=8m,mode=1777",
            command=(
                "redis-server",
                "--save",
                "",
                "--appendonly",
                "no",
                "--slowlog-log-slower-than",
                "0",
                "--slowlog-max-len",
                "4096",
                "--bind",
                "0.0.0.0",
                "--protected-mode",
                "no",
            ),
        )
        if routes:
            relay = create(
                "relay",
                lab.PYTHON,
                command=(
                    "python",
                    "-I",
                    "-B",
                    "-c",
                    WORKER.with_name("stall_relay.py").read_text(encoding="utf8"),
                ),
            )
        client = create(
            "bridge",
            lab.PYTHON,
            "-e",
            "PYTHONPATH=/tmp/lib",
            "-e",
            "PYTHONDONTWRITEBYTECODE=1",
            "-e",
            "ARMS=" + arms,
            "-e",
            "HISTORY=" + ("1" if history else "0"),
            "-e",
            "ROUTES=" + ("1" if routes else "0"),
            "-e",
            "OVERLAP=" + ("1" if overlap else "0"),
            "-e",
            "FRAMES=1",
            command=("sleep", "360"),
        )
        prepare(client, data, history, overlap)
        cart = create(
            "cart",
            lab.CART,
            "-e",
            "REDIS_ADDR=bridge:16379",
            "-e",
            "Logging__LogLevel__Microsoft.AspNetCore.Hosting.Diagnostics=Information",
            "-e",
            "Logging__Console__FormatterName=json",
            "-e",
            "Logging__Console__FormatterOptions__IncludeScopes=true",
        )
        identities = (cart, client, redis)
        targets = {"A": cart, "B": redis}
        if routes:
            targets["C"] = relay
            identities += (relay,)
            route_ips = addresses(relay=relay, bridge=client, redis=redis)
            with (folder / "sources.json").open("x", encoding="utf8") as f:
                json.dump(route_ips, f)
        if any(state(cid) for cid in identities):
            raise RuntimeError("unexpected paused state")
        time.sleep(1)
        try:
            with (
                (folder / "stderr.txt").open("xb") as err,
                subprocess.Popen(
                    [
                        "docker",
                        "exec",
                        "-i",
                        client,
                        "python",
                        "-u",
                        "/tmp/" + WORKER.name,
                    ],
                    stdin=subprocess.PIPE,
                    stdout=subprocess.PIPE,
                    stderr=err,
                ) as proc,
            ):
                try:
                    supervise(proc, targets, arms, folder)
                finally:
                    if proc.poll() is None:
                        proc.kill()
        finally:
            (folder / "server.jsonl").write_bytes(docker("logs", "--timestamps", cart))
            (folder / "redis.json").write_bytes(
                docker("exec", redis, "redis-cli", "--json", "SLOWLOG", "GET", "4096")
            )
        if any(state(cid) for cid in identities):
            raise RuntimeError("trial still paused")
        if routes and route_ips != addresses(relay=relay, bridge=client, redis=redis):
            raise RuntimeError("route address changed")
    print("trial containers and network released", flush=True)
    result = score.collect(folder, formal)
    print("quality", result["quality"], result["issues"])


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("wheel", type=Path)
    parser.add_argument("folder", type=Path)
    parser.add_argument("--formal", action="store_true")
    group = parser.add_mutually_exclusive_group()
    group.add_argument("--history", action="store_true")
    group.add_argument("--routes", action="store_true")
    group.add_argument("--overlap", action="store_true")
    args = parser.parse_args()
    collect(
        args.wheel, args.folder, args.formal, args.history, args.routes, args.overlap
    )
