"""Local dispatch reservations for bounded Holmes batches. No model or cluster access."""

from __future__ import annotations

import json
import os
import time
import re
from hashlib import sha256
from contextlib import contextmanager
from pathlib import Path
from uuid import uuid4

from .holmes_io import read_response, write_atomic


@contextmanager
def lock(folder: Path, name: str, *, wait: float = 0):
    """Hold an OS lock, released even after process death. The lock file is never replaced."""
    folder.mkdir(parents=True, exist_ok=True)
    if folder.is_symlink():
        raise ValueError("unexpected journal link")
    if os.name == "nt":
        import msvcrt

        def acquire(stream):
            stream.seek(0)
            msvcrt.locking(stream.fileno(), msvcrt.LK_NBLCK, 1)
    else:
        import fcntl

        def acquire(stream):
            fcntl.flock(stream.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)

    deadline = time.monotonic() + wait
    with (folder / f"{name}.lock").open("a+b") as stream:
        while True:
            try:
                acquire(stream)
                break
            except OSError as exc:
                if time.monotonic() >= deadline:
                    raise SystemExit("batch already running or shared file lock unavailable") from exc
                time.sleep(0.05)
        yield


class Journal:
    """Caller holds a per-shard lock through execution and 'publish' during each update."""

    def __init__(self, output: Path):
        self.directory = output / ".batch"
        self.manifest = self.directory / "plan.json"
        self.starts = self.directory / "starts"

    def exclusive(self, shard):
        return lock(self.directory, f"worker-{shard}")

    def publishing(self):
        return lock(self.directory, "publish", wait=15.0)

    def configure(self, plan: dict, existing: list[dict], limit: int | None):
        if self.starts.is_symlink() or self.manifest.is_symlink():
            raise SystemExit("invalid journal directory")
        self.starts.mkdir(exist_ok=True)
        known = {item["dispatch"] for item in existing if item.get("dispatch")}
        if not known.issubset({p.stem for p in self.starts.glob("*.json")}):
            raise SystemExit("missing dispatch receipts; reconcile before continuing")
        if self.manifest.exists():
            previous = read_response(self.manifest)
            if previous["plan"] != plan:
                raise SystemExit("batch parameters changed; continue the same plan or choose a new tag")
            old = previous["max_starts"]
            if limit is None or limit == old:
                return
            if old is not None and limit < old:
                raise SystemExit("conflicting batch limit; use the saved limit or an explicit increase")
            previous["max_starts"] = limit
            config = previous
        else:
            if any(self.starts.iterdir()):
                raise SystemExit("dispatch history exists but plan is missing")
            # Earlier versions retained only the last attempt. Do not guess about older retries.
            config = {"version": 1, "plan": plan, "legacy_rows": len(existing), "max_starts": limit}
        write_atomic(self.manifest, json.dumps(config, indent=2) + "\n")

    def reserve(self, key, cluster, retry, previously_failed=False):
        """Reserve before spawning, including for an attempt that may time out or be interrupted."""
        plan = read_response(self.manifest)
        records = [read_response(p) for p in self.starts.glob("*.json")]
        related = [r for r in records if (r["scenario"], r["repeat"]) == key]
        if any(r["state"] == "success" for r in related):
            raise SystemExit("a successful dispatch is missing from the results; reconcile before continuing")
        if (related or previously_failed) and not retry:
            raise SystemExit(
                "previous attempt failed or was interrupted; check usage and reset before --retry-failed"
            )
        if plan["max_starts"] is not None and len(records) + plan["legacy_rows"] >= plan["max_starts"]:
            raise SystemExit("batch start limit reached; no further pilot started")
        record = {"scenario": key[0], "repeat": key[1], "cluster": cluster, "state": "reserved"}
        ticket = uuid4().hex
        write_atomic(self.starts / (ticket + ".json"), json.dumps(record) + "\n")
        return ticket

    def stage(self, shard, row, answer):
        """After a successful pilot and reset, persist enough state to finish without repeating it."""
        path = self.directory / f"ready-{shard}.json"
        if path.exists() or path.is_symlink():
            raise ValueError("unfinished publication")
        item = {"row": row, "sha256": sha256(answer.read_bytes()).hexdigest()}
        write_atomic(path, json.dumps(item, ensure_ascii=False, allow_nan=False))

    def publish(self, shard, mine, rows, destination):
        path = self.directory / f"ready-{shard}.json"
        if not path.exists() and not path.is_symlink():
            return rows
        item = read_response(path)
        row = item["row"]
        key = (row["scenario"], row["repeat"])
        ticket = row["dispatch"]
        if key not in mine or row.get("error") or not re.fullmatch("[0-9a-f]{32}", ticket):
            raise ValueError("unexpected pending run")
        receipt = read_response(self.starts / f"{ticket}.json")
        if (receipt["scenario"], receipt["repeat"]) != key or receipt["state"] not in {"reserved", "success"}:
            raise ValueError("pending run differs from its reservation")
        previous = [r for r in rows if (r["scenario"], r["repeat"]) == key]
        if any(not r.get("error") and r != row for r in previous):
            raise ValueError("conflicting successful record")
        final = self.directory.parent / f"{key[0]}-r{key[1]}.json"
        attempt = self.directory / "attempts" / ticket / final.name
        if final.is_symlink() or attempt.is_symlink() or final.exists() == attempt.exists():
            raise ValueError("expected one answer artifact")
        current = final if final.exists() else attempt
        if not current.is_file() or sha256(current.read_bytes()).hexdigest() != item["sha256"]:
            raise ValueError("pending answer has changed")
        if current == attempt:
            attempt.rename(final)
        records = [r for r in rows if (r["scenario"], r["repeat"]) != key] + [row]
        write_atomic(destination, "".join(json.dumps(r, ensure_ascii=False) + "\n" for r in records))
        if receipt["state"] != "success":
            self.finish(ticket, row)
        path.unlink()
        return records

    def finish(self, ticket, row):
        path = self.starts / f"{ticket}.json"
        record = read_response(path)
        if record["state"] != "reserved" or (record["scenario"], record["repeat"]) != (
            row["scenario"],
            row["repeat"],
        ):
            raise ValueError("reservation mismatch")
        record.update(
            state="failed" if row.get("error") else "success",
            exit=row.get("exit"),
            total_tokens=row.get("total_tokens"),
        )
        write_atomic(path, json.dumps(record) + "\n")
