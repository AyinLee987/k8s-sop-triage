"""Optional private usage bindings for fully registered blind packets."""

import re
from collections import defaultdict

from triage import holmes_io
from triage.batch_journal import Journal
from triage.grading import digest


def _total(item):
    value = item.get("total_tokens")
    if (value is not None and not holmes_io.valid_counter(value)) or type(
        item.get("usage_incomplete", False)
    ) is not bool:
        raise ValueError("invalid dispatch usage")
    return value


def check_answer(data, row):
    """Check the bytes used to prepare the packet against final batch accounting."""
    total = _total(data)
    if total != _total(row) or (data.get("usage_incomplete", False) and not row.get("usage_incomplete", False)):
        raise ValueError("answer and index disagree on usage")


def _job(row, records):
    ticket = row.get("dispatch")
    success = records.get(ticket)
    if (
        not success
        or success["state"] != "success"
        or sum(r["state"] == "success" for r in records.values()) != 1
        or row.get("error")
        or row.get("cluster") != success["cluster"]
        or success.get("row_sha256") != digest(row)
        or not isinstance(row.get("answer_sha256"), str)
        or not re.fullmatch("[a-f0-9]{64}", row["answer_sha256"])
        or success.get("sha256") != row["answer_sha256"]
        or _total(success) != _total(row)
    ):
        raise ValueError("missing or inconsistent successful dispatch")
    known, partial = [], 0
    for receipt in records.values():
        amount = _total(receipt)
        if receipt["state"] == "reserved" and amount is not None:
            raise ValueError("unexpected usage on an unresolved reservation")
        if amount is not None:
            known.append(amount)
            partial += int(
                receipt["state"] != "success"
                or receipt.get("usage_incomplete", False)
                or row.get("usage_incomplete", False)
            )
    return {
        "usage_sha256": digest(records),
        "attempts": len(records),
        "failed": sum(r["state"] == "failed" for r in records.values()),
        "reserved": sum(r["state"] == "reserved" for r in records.values()),
        "missing": len(records) - len(known),
        "partial": partial,
        "known_tokens": sum(known) if known else None,
    }


def snapshot(folder, rows, config):
    """One summary per final job. Receipt IDs stay inside the digest.

    Called only after the complete coverage check. Recheck the journal and
    all success bindings without opening any answer or attempt files.
    """
    if (
        not isinstance(config, dict)
        or config.get("version") != 2
        or config.get("legacy") != {}
        or config.get("prior_plan_unknown", False) is not False
        or type(config.get("planned_repeats")) is not int
        or config["planned_repeats"] < 1
        or not isinstance(config.get("tickets"), dict)
    ):
        raise ValueError("usage requires a complete registered plan")
    limit = config.get("max_starts")
    if limit is not None and (type(limit) is not int or limit < 1 or len(config["tickets"]) > limit):
        raise ValueError("invalid dispatch limit")
    try:
        receipts = Journal(folder).settled_records(config)
        grouped = defaultdict(dict)
        for ticket, record in receipts.items():
            sid, rep = record["scenario"], record["repeat"]
            if (
                not re.fullmatch("[a-f0-9]{32}", ticket)
                or not isinstance(sid, str)
                or type(rep) is not int
                or rep < 1
                or not isinstance(record["cluster"], str)
                or digest(config["tickets"][ticket]) != digest([sid, rep, record["cluster"]])
            ):
                raise ValueError("invalid dispatch identity")
            grouped[sid, rep][ticket] = record
        by_job = {(r["scenario"], r["repeat"]): r for r in rows}
        if not by_job or len(by_job) != len(rows) or grouped.keys() != by_job.keys():
            raise ValueError("incomplete dispatch ledger")
        return {key: _job(row, grouped[key]) for key, row in by_job.items()}
    except (KeyError, TypeError, IndexError, AttributeError, SystemExit, OSError, RecursionError) as error:
        raise ValueError("cannot verify dispatch receipts") from error
