"""Local dispatch reservations for bounded Holmes batches. No model or cluster access."""

from __future__ import annotations

import json
import os
import re
import time
from contextlib import contextmanager
from hashlib import sha256
from pathlib import Path
from uuid import uuid4

from . import pilot_status
from .holmes_io import (
    parse_object,
    problem,
    read_payload,
    read_response,
    reported_error,
    usage,
    write_atomic,
)


def _row_hash(row):
    raw = json.dumps(row, sort_keys=True, allow_nan=False, separators=(",", ":"))
    return sha256(raw.encode()).hexdigest()


def _staged_hash(row, path):
    """Tie a staged file to the exact pilot input, including during crash recovery."""
    try:
        digest = sha256(read_payload(path)).hexdigest()
    except (OSError, ValueError) as exc:
        raise ValueError("pending answer is missing or has changed") from exc
    # Earlier rows recorded only the separate ready and receipt digests.
    if "answer_sha256" in row and row["answer_sha256"] != digest:
        raise ValueError("answer has changed since the pilot was read")
    return digest


def _filename(row):
    return f"{row['scenario']}-r{row['repeat']}.json"


def _record_repeats(config, requested, rows, *, resumed):
    """Retain the largest requested repeat count independently of the pilot start cap."""
    if requested is None:
        return False
    previous = config.get("planned_repeats", 0)
    observed = [row["repeat"] for row in rows] + [rep for _, rep, _ in config["tickets"].values()]
    if "planned_repeats" in config:
        observed.append(previous)
    if any(type(n) is not int or n < 1 for n in [requested, *observed]):
        raise SystemExit("invalid batch repeat target")
    if type(config.get("prior_plan_unknown", False)) is not bool:
        raise SystemExit("invalid batch plan history")
    high = max(observed, default=0)
    if previous and high > previous:
        raise SystemExit("registered run exceeds saved repeat target")
    if previous >= requested:
        return False
    if (resumed and not previous) or config["legacy"]:
        # Earlier versions did not save intent. A prior ticket without an
        # index row still proves at least that many repeats were requested.
        config["prior_plan_unknown"] = True
    config["planned_repeats"] = max(requested, high)
    return True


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

    def __init__(self, output: Path, *, family: str = "holmes_batch"):
        if family not in {"holmes_batch", "admission"}:
            raise ValueError("unknown batch family")
        self.family = family
        self.directory = output / ".batch"
        self.manifest = self.directory / "plan.json"
        self.starts = self.directory / "starts"
        self._policy = None
        self._tickets = {}
        self._limit = None
        self._repeats = None

    @staticmethod
    def _check_limit(value):
        if value is not None and (type(value) is not int or value < 1):
            raise SystemExit("invalid batch start limit")

    def _remember(self, config):
        # Successful configuration/reservation only. Other shards may append tickets,
        # finish previously reserved work and explicitly raise either shared limit.
        self._policy = _row_hash([config["plan"], config["legacy"]])
        self._tickets = dict(config["tickets"])
        self._limit = config["max_starts"]
        self._repeats = config.get("planned_repeats")

    def _check_history(self, config):
        if (
            type(config.get("version")) is not int or config["version"] != 2
            or not isinstance(config.get("plan"), dict)
            or not isinstance(config.get("tickets"), dict)
            or not isinstance(config.get("legacy"), dict)
            or "max_starts" not in config
        ):
            raise SystemExit("invalid batch journal")
        cap = config["max_starts"]
        self._check_limit(cap)
        if "planned_repeats" in config:
            repeats = config["planned_repeats"]
            if type(repeats) is not int or repeats < 1:
                raise SystemExit("invalid batch repeat target")
        if self._policy is not None and (
            _row_hash([config["plan"], config["legacy"]]) != self._policy
            or (self._limit is not None and (cap is None or cap < self._limit))
            or (self._repeats is not None and config.get("planned_repeats", 0) < self._repeats)
            or any(config["tickets"].get(k) != v for k, v in self._tickets.items())
        ):
            raise SystemExit("batch journal changed or rolled back during dispatch")

    def exclusive(self, shard):
        return lock(self.directory, f"worker-{shard}")

    def publishing(self):
        return lock(self.directory, "publish", wait=15.0)

    def _records(self, config):
        """A lost receipt must not refund a start, even if there is no results row yet."""
        self._check_history(config)
        records = {p.stem: read_response(p) for p in self.starts.glob("*.json")}
        attempts = self.directory / "attempts"
        if (
            records.keys() != config["tickets"].keys()
            or attempts.is_symlink()
            or (
                attempts.exists() and any(p.name not in records or p.is_symlink() for p in attempts.iterdir())
            )
        ):
            raise SystemExit("missing or unexpected dispatch receipts; reconcile before continuing")
        for ticket, record in records.items():
            pilot_status.validate(record, receipt=True)
            identity = [record["scenario"], record["repeat"], record["cluster"]]
            if (
                type(record["repeat"]) is not int or record["repeat"] < 1
                or not isinstance(record["scenario"], str) or not record["scenario"]
                or not isinstance(record["cluster"], str)
                or _row_hash(identity) != _row_hash(config["tickets"][ticket])
                or record["state"] not in {"reserved", "failed", "success"}
            ):
                raise SystemExit("invalid dispatch receipt")
        return records

    def settled_records(self, expected_config):
        """Read completed-batch receipts without a lock file, pending publications or answer bodies.

        A superseded reservation may still be unresolved. Detect concurrent changes
        across two reads, without claiming an atomic snapshot of an active batch.
        """
        expected = _row_hash(expected_config)

        def current():
            if any(self.directory.glob("ready-*.json")) or _row_hash(read_response(self.manifest)) != expected:
                raise ValueError("pending publication or changed journal")

        current()
        records = self._records(expected_config)
        if _row_hash(records) != _row_hash(self._records(expected_config)):
            raise ValueError("changed dispatch receipts")
        current()
        return records

    def _target(self, row):
        target = self.directory.parent / _filename(row)
        expected = f"results/{self.family}/{target.parent.name}/{target.name}"
        if row.get("answer_file", "").replace("\\", "/") != expected:
            raise SystemExit("unexpected successful answer path")
        return target

    def _answer_hash(self, row, *, accepting=False):
        target = self._target(row)
        if not target.is_file() or target.is_symlink():
            raise SystemExit("missing successful answer; check saved artifacts before continuing")
        payload = read_payload(target)
        if accepting and (row.get("exit") != 0 or problem(parse_object(payload))):
            raise SystemExit("invalid legacy answer; review before continuing")
        digest = sha256(payload).hexdigest()
        if "answer_sha256" in row and row["answer_sha256"] != digest:
            raise SystemExit("successful answer has changed")
        return digest

    def _verify_index(self, config, rows):
        records = self._records(config)
        verified = {}
        successes = {ticket for ticket, rec in records.items() if rec["state"] == "success"}
        legacy = set(config["legacy"])
        for row in rows:
            name = _filename(row)
            ticket = row.get("dispatch")
            legacy.discard(name)
            if not ticket:
                old = config["legacy"].get(name)
                if not old or old["row_sha256"] != _row_hash(row):
                    raise SystemExit("unknown or changed legacy result")
                digest = old["sha256"]
            else:
                rec = records.get(ticket)
                if not rec or not pilot_status.matches(row, rec) or any(
                    rec[k] != row[k] for k in ("scenario", "repeat", "cluster")
                ):
                    raise SystemExit("result does not match its dispatch receipt")
                if row.get("error"):
                    # A crash while recording a failure can leave the receipt reserved.
                    if rec["state"] == "success":
                        raise SystemExit("successful receipt conflicts with failed row")
                    continue
                if rec["state"] == "reserved":
                    # The index was saved before finish(). Only the matching ready record can vouch for it.
                    owner = int(row.get("shard", "1/1").split("/")[0])
                    pending = read_response(self.directory / f"ready-{owner}.json")
                    if pending.get("row") != row or pending.get("row_sha256") != _row_hash(row):
                        raise SystemExit("pending result does not match index")
                    digest = pending.get("sha256")
                elif rec["state"] == "success" and rec.get("row_sha256") == _row_hash(row):
                    successes.remove(ticket)
                    digest = rec["sha256"]
                else:
                    raise SystemExit("successful row conflicts with dispatch receipt")
            if not row.get("error"):
                if self._answer_hash(row) != digest:
                    raise SystemExit("successful answer has changed")
                verified[name] = digest
        if successes or legacy:
            raise SystemExit("missing result from batch index; reconcile before continuing")
        return verified

    def inspect(self, rows, *, expected_config=None) -> dict[str, str] | None:
        """Return verified filename-to-digest pairs or None for an unjournaled historical batch."""
        if not self.manifest.exists():
            if expected_config is not None or any("dispatch" in row for row in rows) or any(self.starts.glob("*.json")):
                raise SystemExit("missing journal for dispatched results")
            return None
        plan = read_response(self.manifest)
        if expected_config is not None and _row_hash(plan) != _row_hash(expected_config):
            raise SystemExit("batch journal changed during inspection")
        if plan.get("version") != 2 or any(self.directory.glob("ready-*.json")):
            raise SystemExit("pending or unsupported journal; reconcile before analysis")
        return self._verify_index(plan, rows)

    def usage_snapshot(self, rows):
        """Under the publish lock, join the all-shard index to one record per dispatch.

        Do not open in-flight attempt files. Only a verified ready artifact can
        report a successful result before its receipt has been committed.
        """
        config = read_response(self.manifest)
        limit = config["max_starts"]
        if config.get("version") != 2 or (limit is not None and (type(limit) is not int or limit < 1)):
            raise ValueError("invalid usage plan")
        records = self._records(config)
        legacy = dict(config["legacy"])
        adopted = []
        indexed = set()
        awaiting = set()
        for row in rows:
            ticket = row.get("dispatch")
            if not ticket:
                if legacy.pop(_filename(row))["row_sha256"] != _row_hash(row):
                    raise ValueError("changed historical usage row")
                adopted.append(row)
                continue
            receipt = records[ticket]
            if ticket in indexed or not pilot_status.matches(row, receipt) or any(
                receipt[k] != row[k] for k in ("scenario", "repeat", "cluster")
            ):
                raise ValueError("ambiguous usage row")
            indexed.add(ticket)
            if receipt["state"] == "reserved":
                # The index write precedes finish() for both failed and successful attempts.
                if row.get("error"):
                    receipt["total_tokens"] = row.get("total_tokens")
                else:
                    awaiting.add(ticket)
            elif (
                usage(receipt).get("total_tokens") != usage(row).get("total_tokens")
                or (receipt["state"] == "failed") != bool(row.get("error"))
                or (receipt["state"] == "success" and receipt.get("row_sha256") != _row_hash(row))
            ):
                raise ValueError("inconsistent usage receipt")
            receipt["usage_incomplete"] = row.get("usage_incomplete")
        for path in self.directory.glob("ready-*.json"):
            item, _, _, _ = self._publication(path, rows, config)
            row = item["row"]
            receipt = records[row["dispatch"]]
            if receipt["state"] == "reserved":
                awaiting.discard(row["dispatch"])
                receipt.update(
                    state="ready", total_tokens=row.get("total_tokens"), usage_incomplete=row.get("usage_incomplete")
                )
        if awaiting or any(r["state"] == "success" and t not in indexed for t, r in records.items()):
            raise ValueError("missing successful usage row")
        # A newly published retry can hide an adopted failure in the current index.
        # Its old manifest entry may predate the optional counter.
        for old in legacy.values():
            if old["sha256"] is not None:
                raise ValueError("missing historical success")
            adopted.append({"error": True, "total_tokens": old.get("total_tokens")})
        return limit, list(records.values()), adopted

    def _ready_keys(self, config, rows):
        """A ready answer is a success awaiting publication, even before the index write."""
        keys = set()
        for path in self.directory.glob("ready-*.json"):
            item, _, _, _ = self._publication(path, rows, config)
            key = (item["row"]["scenario"], item["row"]["repeat"])
            if key in keys:
                raise ValueError("duplicate pending run")
            keys.add(key)
        return keys

    def require_retry(self, mine, rows):
        """A misspelled retry tag must never silently create a new paid plan."""
        plan = read_response(self.manifest)
        receipts = self._records(plan).values()
        failed = {(r["scenario"], r["repeat"]) for r in rows if r.get("error")}
        done = {(r["scenario"], r["repeat"]) for r in rows if not r.get("error")}
        # Exclude the entire job, including older failed tickets for the same repeat.
        done.update(self._ready_keys(plan, rows))
        pending = {(r["scenario"], r["repeat"]) for r in receipts if r["state"] != "success"}
        if not ((failed | pending) - done) & mine:
            raise SystemExit("no failed or interrupted run to retry in this plan")

    def configure(
        self,
        plan: dict,
        existing: list[dict],
        limit: int | None,
        *,
        accept_legacy=False,
        retry_jobs=None,
        planned_repeats: int | None = None,
    ):
        """False permits only a summary of records from before journaling was introduced."""
        self._check_limit(limit)
        if self.starts.is_symlink() or self.manifest.is_symlink():
            raise SystemExit("invalid journal directory")
        self.starts.mkdir(exist_ok=True)
        if self.manifest.exists():
            previous = read_response(self.manifest)
            if previous.get("version") != 2 or accept_legacy:
                raise SystemExit("expected journal v2 without --accept-legacy; review the existing batch")
            if _row_hash(previous["plan"]) != _row_hash(plan):
                raise SystemExit("batch parameters changed; continue the same plan or choose a new tag")
            self._verify_index(previous, existing)
            if retry_jobs is not None:
                self.require_retry(retry_jobs, existing)
            old = previous["max_starts"]
            if old is not None and limit is not None and limit < old:
                raise SystemExit("conflicting batch limit; use the saved limit or an explicit increase")
            expanded = _record_repeats(previous, planned_repeats, existing, resumed=True)
            if not expanded and (limit is None or limit == old):
                self._remember(previous)
                return True
            if retry_jobs is None:
                # Verify pending publications on all shards before changing the target or the cap.
                self._ready_keys(previous, existing)
            if limit is not None:
                previous["max_starts"] = limit
            config = previous
        else:
            if self._policy is not None:
                raise SystemExit("previously configured journal is missing")
            if retry_jobs is not None:
                raise SystemExit("--retry-failed requires an existing journaled tag")
            if (
                any(self.starts.iterdir())
                or (self.directory / "attempts").exists()
                or any(self.directory.glob("ready-*.json"))
                or any("dispatch" in row for row in existing)
            ):
                raise SystemExit("dispatch history exists but plan is missing")
            if existing and not accept_legacy:
                return False
            if accept_legacy and not existing:
                raise SystemExit("--accept-legacy requires an unregistered historical batch")
            # Earlier versions retained only the last attempt. Do not guess about older retries.
            legacy = {
                _filename(row): {
                    "row_sha256": _row_hash(row),
                    "sha256": None if row.get("error") else self._answer_hash(row, accepting=True),
                    **({"total_tokens": usage(row).get("total_tokens")} if row.get("error") else {}),
                }
                for row in existing
            }
            config = {
                "version": 2,
                "plan": plan,
                "legacy": legacy,
                "tickets": {},
                "max_starts": limit,
            }
            _record_repeats(config, planned_repeats, existing, resumed=False)
        write_atomic(self.manifest, json.dumps(config, indent=2) + "\n")
        self._remember(config)
        return True

    def reserve(self, key, cluster, retry, previously_failed=False):
        """Reserve before spawning, including for an attempt that may time out or be interrupted."""
        if (
            not isinstance(key, tuple) or len(key) != 2
            or not isinstance(key[0], str) or not key[0]
            or type(key[1]) is not int or key[1] < 1
            or not isinstance(cluster, str)
        ):
            raise SystemExit("invalid dispatch identity")
        plan = read_response(self.manifest)
        records = self._records(plan).values()
        related = [r for r in records if (r["scenario"], r["repeat"]) == key]
        if any(r["state"] == "success" for r in related):
            raise SystemExit("a successful dispatch is missing from the results; reconcile before continuing")
        if (related or previously_failed) and not retry:
            raise SystemExit(
                "previous attempt failed or was interrupted; check usage and reset before --retry-failed"
            )
        if plan["max_starts"] is not None and len(records) + len(plan["legacy"]) >= plan["max_starts"]:
            raise SystemExit("batch start limit reached; no further pilot started")
        record = {
            "scenario": key[0],
            "repeat": key[1],
            "cluster": cluster,
            "state": "reserved",
        }
        ticket = uuid4().hex
        if ticket in plan["tickets"]:
            raise SystemExit("duplicate dispatch ticket")
        # Record the identity independently. If the second write fails, refuse to spend until reconciled.
        plan["tickets"][ticket] = [*key, cluster]
        write_atomic(self.manifest, json.dumps(plan, indent=2) + "\n")
        write_atomic(self.starts / (ticket + ".json"), json.dumps(record) + "\n")
        self._remember(plan)
        return ticket

    def stage(self, shard, row, answer):
        """After a successful pilot and reset, persist enough state to finish without repeating it."""
        path = self.directory / f"ready-{shard}.json"
        if path.exists() or path.is_symlink():
            raise ValueError("unfinished publication")
        item = {"row": row, "row_sha256": _row_hash(row), "sha256": _staged_hash(row, answer)}
        write_atomic(path, json.dumps(item, ensure_ascii=False, allow_nan=False))

    def _publication(self, path, rows, config, mine=None):
        """Validate without moving an answer, editing the index or completing a receipt."""
        item = read_response(path)
        row = item.get("row")
        owner = re.fullmatch(r"ready-([1-9][0-9]*)\.json", path.name)
        shards = config["plan"].get("shards", 1)
        if not isinstance(row, dict) or not owner or not 1 <= int(owner[1]) <= shards:
            raise ValueError("unexpected pending run")
        key = (row.get("scenario"), row.get("repeat"))
        ticket = row.get("dispatch")
        if (
            not isinstance(key[0], str) or type(key[1]) is not int or key[1] < 1
            or (mine is not None and key not in mine)
            or row.get("shard", "1/1") != f"{owner[1]}/{shards}"
            or pilot_status.FIELD in row
            or reported_error(row.get("error"))
            or type(row.get("exit", 0)) is not int or row.get("exit", 0) != 0
            or not isinstance(row.get("answer_file"), str)
            or item.get("row_sha256") != _row_hash(row)
            or not isinstance(ticket, str)
            or not re.fullmatch("[0-9a-f]{32}", ticket)
            or "cluster" not in row
            or config["tickets"].get(ticket) != [*key, row["cluster"]]
        ):
            raise ValueError("unexpected pending run")
        receipt = read_response(self.starts / f"{ticket}.json")
        if any(receipt[k] != row[k] for k in ("scenario", "repeat", "cluster")) or receipt["state"] not in {
            "reserved",
            "success",
        }:
            raise ValueError("pending run differs from its reservation")
        if receipt["state"] == "success" and (
            receipt.get("sha256") != item.get("sha256") or receipt.get("row_sha256") != item["row_sha256"]
        ):
            raise ValueError("pending answer differs from completed dispatch")
        previous = [r for r in rows if (r["scenario"], r["repeat"]) == key]
        if any(not r.get("error") and _row_hash(r) != item["row_sha256"] for r in previous):
            raise ValueError("conflicting successful record")
        final = self._target(row)
        attempt = self.directory / "attempts" / ticket / final.name
        if final.is_symlink() or attempt.is_symlink() or final.exists() == attempt.exists():
            raise ValueError("expected one answer artifact")
        current = final if final.exists() else attempt
        if _staged_hash(row, current) != item.get("sha256"):
            raise ValueError("pending answer has changed")
        return item, receipt, current, final

    def publish(self, shard, mine, rows, destination):
        path = self.directory / f"ready-{shard}.json"
        if not path.exists() and not path.is_symlink():
            return rows
        item, receipt, current, final = self._publication(path, rows, read_response(self.manifest), mine)
        row = item["row"]
        key = (row["scenario"], row["repeat"])
        if current != final:
            current.rename(final)
        # Keep the ready file for recovery if the move or index update raced with another writer.
        if _staged_hash(row, final) != item["sha256"]:
            raise ValueError("published answer has changed")
        records = [r for r in rows if (r["scenario"], r["repeat"]) != key] + [row]
        write_atomic(
            destination,
            "".join(json.dumps(r, ensure_ascii=False) + "\n" for r in records),
        )
        if _staged_hash(row, final) != item["sha256"]:
            raise ValueError("answer changed while publishing index")
        if receipt["state"] != "success":
            self.finish(row["dispatch"], row, item["sha256"])
        path.unlink()
        return records

    def finish(self, ticket, row, answer_hash=None):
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
        if stage := pilot_status.validate(row):
            record[pilot_status.FIELD] = stage
        if not row.get("error"):
            if not answer_hash:
                raise ValueError("missing successful answer digest")
            if "answer_sha256" in row and row["answer_sha256"] != answer_hash:
                raise ValueError("receipt does not match the pilot answer")
            record.update(sha256=answer_hash, row_sha256=_row_hash(row))
        write_atomic(path, json.dumps(record) + "\n")
