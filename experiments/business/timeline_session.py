"""Owner-side replay for independent multi-round cart investigations.

The investigator receives only the current public packet and returns one
action per open ticket. Never give the investigator the batch or this process.
The owner persists packets/actions and rechecks them before any scoring.
"""

from __future__ import annotations

import io
import json
from pathlib import Path
from tempfile import TemporaryDirectory

from . import challenge, timeline


def _require(ok):
    if not ok:
        raise ValueError("inconsistent timeline exchange")


def _same(a, b):
    return challenge._encode(a) == challenge._encode(b)


def _read(path):
    def distinct(pairs):
        result = dict(pairs)
        _require(len(result) == len(pairs))
        return result

    data = json.loads(path.read_text(encoding="utf-8-sig"), object_pairs_hook=distinct)
    challenge._encode(data)
    return data


def _write(path, data):
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("xb") as stream:
        stream.write(challenge._encode(data))


def _replay(batch, name, requests):
    # Reuse the real protocol, including invalid attempts and early termination.
    lines = [challenge._encode(q).decode() for q in requests]
    _require(all(len(line) <= 8192 for line in lines))
    stdout = io.StringIO()
    with TemporaryDirectory() as tmp:
        root = Path(tmp)
        timeline.play(batch, name, root, io.StringIO("".join(lines)), stdout)
        rows = [json.loads(line) for line in (root / (name + ".jsonl")).read_bytes().splitlines()]
    ticket, *answers = map(json.loads, stdout.getvalue().splitlines())
    _require(ticket["prompt_revision"] == 3 and len(requests) == len(rows) == len(answers))
    for action, reply, row in zip(requests, answers, rows, strict=True):
        _require(_same(row, {"request": action, "reply": reply}))
    return ticket, rows


class Exchange:
    """Trusted recorder. Packet paths are under owner control. Expose only packet data."""

    def __init__(self, batch: Path, root: Path, names: list[str]):
        _require(0 < len(names) <= 26 and len(set(names)) == len(names))
        _require(all(challenge.ID.fullmatch(n) for n in names))
        self.batch = batch
        self.root = root
        self.names = {chr(ord("A") + i): n for i, n in enumerate(names)}

    def _packet(self, commands):
        tasks = {}
        protocol = None
        for label, name in self.names.items():
            ticket, rows = _replay(self.batch, name, commands[label])
            task = {k: ticket.pop(k) for k in ("session", "as_of")}
            if protocol is None:
                protocol = ticket
            _require(_same(protocol, ticket))
            done = bool(rows and rows[-1]["reply"] == {"received": True})
            tasks[label] = {
                **task,
                "history": rows,
                "submitted": done,
                "remaining": 0 if done else timeline.LIMIT - len(rows),
            }
        return {"protocol": protocol, "tickets": tasks}

    def _run(self, rounds):
        _require(type(rounds) is int and 0 <= rounds <= timeline.LIMIT + 1)
        commands = {label: [] for label in self.names}
        packet = self._packet(commands)
        for n in range(1, rounds + 1):
            _require(_same(_read(self.root / f"input-{n}.json"), packet))
            actions = _read(self.root / f"actions-{n}.json")
            self._append(packet, commands, actions)
            packet = self._packet(commands)
        return commands, packet

    @staticmethod
    def _append(packet, commands, actions):
        active = {label for label, t in packet["tickets"].items() if not t["submitted"]}
        _require(active and type(actions) is dict and active == set(actions))
        for label, request in actions.items():
            commands[label].append(request)

    def start(self):
        _, packet = self._run(0)
        _write(self.root / "input-1.json", packet)
        return packet

    def accept(self, number: int, actions):
        commands, current = self._run(number - 1)
        _require(_same(current, _read(self.root / f"input-{number}.json")))
        self._append(current, commands, actions)
        packet = self._packet(commands)
        _write(self.root / f"actions-{number}.json", actions)
        _write(self.root / f"input-{number + 1}.json", packet)
        return packet

    def finish(self, rounds: int, out: Path):
        _, packet = self._run(rounds)
        _require(_same(packet, _read(self.root / f"input-{rounds + 1}.json")))
        _require(all(t["submitted"] for t in packet["tickets"].values()))
        out.mkdir(parents=True, exist_ok=True)
        for label, name in self.names.items():
            with (out / f"{name}.jsonl").open("xb") as stream:
                for row in packet["tickets"][label]["history"]:
                    stream.write(challenge._encode(row))
        return packet
