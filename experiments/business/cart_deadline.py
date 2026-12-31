"""Run an isolated R424 trial using three local images and a verified Linux wheel.

Example: python -m experiments.business.cart_deadline <grpc-wheel> <new-directory> [--formal]
The directory contains raw logs with generated identifiers. Do not publish it.
"""

import argparse
import hashlib
import json
import re
import secrets
import subprocess
import time
from contextlib import contextmanager
from pathlib import Path

CART = "us-central1-docker.pkg.dev/google-samples/microservices-demo/cartservice@sha256:598efe871d0251cbd35729972acb23c0723cb7aca451503ba10fb8116aecb958"
REDIS = "redis@sha256:02419de7eddf55aa5bcf49efb74e88fa8d931b4d77c07eff8a6b2144472b6952"
PYTHON = (
    "python@sha256:5b5fe805d367f8f5a359ded6ab2652b7f9a206453ee6ee789c0045ba6ec15016"
)
# grpcio 1.71.0 cp312 manylinux x86_64 from PyPI.
WHEEL = "d5170929109450a2c031cfe87d6716f2fae39695ad5335d9106ae88cc32dc84c"
WORKER = Path(__file__).with_name("cart_deadline_worker.py")
LABEL = "org.sop-triage.deadline"


def docker(*args, payload=None, timeout=30):
    return subprocess.run(
        ["docker", *args],
        input=payload,
        check=True,
        timeout=timeout,
        stdout=subprocess.PIPE,
    ).stdout


@contextmanager
def isolated():
    token = "deadline-" + secrets.token_hex(10)
    tag = LABEL + "=" + token
    network = (
        docker(
            "network",
            "create",
            "--driver",
            "bridge",
            "--internal",
            "--label",
            tag,
            token,
        )
        .decode()
        .strip()
    )
    if not re.fullmatch("[0-9a-f]{64}", network):
        raise RuntimeError("unexpected Docker identifier")
    owned = []

    def create(alias, image, *opts, command=()):
        name = token + "-" + alias
        identity = (
            docker(
                "create",
                "--pull=never",
                "--name",
                name,
                "--label",
                tag,
                "--network",
                token,
                "--network-alias",
                alias,
                "--user",
                "1000:1000",
                "--cap-drop=ALL",
                "--security-opt",
                "no-new-privileges",
                "--read-only",
                "--pids-limit",
                "128",
                "--memory",
                "192m",
                "--cpus",
                "1",
                "--log-opt",
                "max-size=4m",
                "--log-opt",
                "max-file=2",
                "--tmpfs",
                "/tmp:rw,exec,nosuid,nodev,size=64m,mode=1777",
                *opts,
                image,
                *command,
            )
            .decode()
            .strip()
        )
        if not re.fullmatch("[0-9a-f]{64}", identity):
            raise RuntimeError("unknown container")
        owned.append(identity)
        (obj,) = json.loads(docker("inspect", identity))
        if (
            obj["Config"]["Labels"].get(LABEL) != token
            or obj["HostConfig"]["PortBindings"]
            or obj["Image"] != image.split("@")[1]
        ):
            raise RuntimeError("unverified container")
        docker("start", identity)
        return identity

    try:
        (meta,) = json.loads(docker("network", "inspect", network))
        if (
            not meta["Internal"]
            or meta["Labels"].get(LABEL) != token
            or meta.get("Containers")
        ):
            raise RuntimeError("network not isolated")
        yield create
    finally:
        for cid in reversed(owned):
            (obj,) = json.loads(docker("inspect", cid))
            if obj["Config"]["Labels"].get(LABEL) == token:
                docker("rm", "-f", "-v", cid)
        (meta,) = json.loads(docker("network", "inspect", network))
        if meta["Labels"].get(LABEL) == token and not meta.get("Containers"):
            docker("network", "rm", network)
        else:
            raise RuntimeError("network still in use")


def collect(wheel, folder, formal=False, frames=False):
    if wheel.stat().st_size != 5910666:
        raise ValueError("wheel size")
    data = wheel.read_bytes()
    if hashlib.sha256(data).hexdigest() != WHEEL:
        raise ValueError("wrong wheel")
    worker = WORKER.read_bytes()
    folder.mkdir()
    with isolated() as create:
        redis = create(
            "redis",
            REDIS,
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
        client = create(
            "bridge",
            PYTHON,
            "-e",
            "PYTHONPATH=/tmp/lib",
            "-e",
            "PYTHONDONTWRITEBYTECODE=1",
            "-e",
            "STUDY=" + ("formal" if formal else "smoke"),
            "-e",
            "FRAMES=" + ("1" if frames else "0"),
            command=("sleep", "360"),
        )
        docker(
            "exec",
            "-i",
            client,
            "python",
            "-I",
            "-c",
            "import io,sys,zipfile;zipfile.ZipFile(io.BytesIO(sys.stdin.buffer.read())).extractall('/tmp/lib')",
            payload=data,
        )
        cart = create(
            "cart",
            CART,
            "-e",
            "REDIS_ADDR=bridge:16379",
            "-e",
            "Logging__LogLevel__Microsoft.AspNetCore.Hosting.Diagnostics=Information",
            "-e",
            "Logging__Console__FormatterName=json",
            "-e",
            "Logging__Console__FormatterOptions__IncludeScopes=true",
        )
        for cid in (cart, client, redis):
            (obj,) = json.loads(docker("inspect", cid))
            (net,) = obj["NetworkSettings"]["Networks"].values()
            if not obj["State"]["Running"] or net["Gateway"] or obj["RestartCount"]:
                raise RuntimeError("unexpected network or startup")
        time.sleep(1)
        try:
            samples = docker(
                "exec", "-i", client, "python", "-u", "-", payload=worker, timeout=230
            )
            if frames:
                samples, _, parts = samples.rstrip().rpartition(b"\n")
                if len(parts) > 16 * 2**20 or set(json.loads(parts)) != {
                    "stamps",
                    "outer",
                    "inner",
                }:
                    raise ValueError("invalid timing export")
                (folder / "local-timing.json").write_bytes(parts)
            (folder / "client.jsonl").write_bytes(samples)
        except (subprocess.CalledProcessError, subprocess.TimeoutExpired) as exc:
            (folder / "incomplete.jsonl").write_bytes(exc.stdout or b"")
            raise
        finally:
            (folder / "server.jsonl").write_bytes(docker("logs", "--timestamps", cart))
            (folder / "redis.json").write_bytes(
                docker("exec", redis, "redis-cli", "--json", "SLOWLOG", "GET", "4096")
            )
        for cid in (cart, client, redis):
            (obj,) = json.loads(docker("inspect", cid))
            if not obj["State"]["Running"] or obj["RestartCount"]:
                raise RuntimeError("unexpected state after trial")
    print("released private network and containers", len(samples.splitlines()))


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("wheel", type=Path)
    parser.add_argument("folder", type=Path)
    parser.add_argument("--formal", action="store_true")
    parser.add_argument("--frames", action="store_true")
    args = parser.parse_args()
    collect(args.wheel, args.folder, args.formal, args.frames)
