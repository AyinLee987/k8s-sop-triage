"""Structural checks shared by the blind graders and the offline review audit."""

import json
import re
from hashlib import sha256

from triage import grading_feedback
from triage.holmes_io import parse_object, read_response

FATES = ("找到", "机制没定", "位置没定", "漏掉", "判给别处")


def cause_fate(cause, *, allow_fate_only=False):
    """Validate a V4 annotation without imputing a reference flag or scoring the fate."""
    fate = cause.get("fate")
    if fate not in FATES:
        raise ValueError("unsupported fate")
    # Older audit fixtures may have just the fate and cause ID. A partial
    # pair of location/mechanism labels is never treated as a missing pair.
    if allow_fate_only and "location" not in cause and "mechanism" not in cause:
        return fate
    loc, mech = cause.get("location"), cause.get("mechanism")
    if (
        loc not in ("对", "没定", "错")
        or mech not in ("对", "如实未定", "没定", "错", "-")
        or (loc == "错") != (mech == "-")
    ):
        raise ValueError("invalid cause label")
    if (
        (loc == "对" and fate not in ("找到", "机制没定"))
        or (loc == mech == "对" and fate != "找到")
        or (loc == "错" and fate not in ("漏掉", "判给别处"))
        or (loc == "没定" and fate == "找到")
    ):
        raise ValueError("cause fate contradicts its labels")
    return fate


def question(run):
    """A blind suffix is an Excel-style column, independent of the repeat number."""
    match = re.fullmatch(r"([A-Za-z][A-Za-z0-9_]*)-[A-Z]+", run) if isinstance(run, str) else None
    if not match:
        raise ValueError("invalid blind run code")
    return match[1]


def _cause_ids(ids, sid):
    if not isinstance(ids, list) or not ids or not all(isinstance(v, str) for v in ids):
        raise ValueError("missing cause identifiers")
    expected = {f"{sid}#{i}" for i in range(1, len(ids) + 1)}
    if set(ids) != expected:
        raise ValueError("duplicate, non-contiguous or unrelated cause identifiers")
    return expected


def validate_causes(grades, key):
    """Require exactly one complete set of cause IDs per blind run, in any order.

    Old packets lack cause_ids. Agreement across repeats alone cannot detect a
    final cause omitted consistently by every grader on every repeat.
    """
    if not isinstance(grades, list) or not grades or not isinstance(key, dict) or len(grades) != len(key):
        raise ValueError("incomplete blind packet")
    seen, by_question, requirements = set(), {}, {}
    labeled = any(isinstance(link, dict) and "cause_decidable" in link for link in key.values())
    for row in grades:
        code = row.get("run") if isinstance(row, dict) else None
        sid = question(code)
        link = key.get(code)
        if code in seen or not isinstance(link, dict):
            raise ValueError("duplicate or unmatched blind run")
        seen.add(code)
        causes = row.get("causes")
        if not isinstance(causes, list) or not all(isinstance(c, dict) for c in causes):
            raise ValueError("invalid cause list")
        ids = _cause_ids([c.get("cause") for c in causes], sid)
        if "cause_ids" in link and _cause_ids(link["cause_ids"], sid) != ids:
            raise ValueError("incomplete cause coverage against manifest")
        if labeled:
            flags = link.get("cause_decidable")
            if (
                "cause_ids" not in link
                or not isinstance(flags, dict)
                or flags.keys() != ids
                or any(type(v) is not bool for v in flags.values())
                or requirements.setdefault(sid, flags) != flags
            ):
                raise ValueError("invalid or conflicting cause decidability")
        if by_question.setdefault(sid, ids) != ids:
            raise ValueError("inconsistent cause coverage across repeats")


def cause_credit(cause, link):
    """Return True, False or None for a legacy label that needs missing reference data.

    Call only after validating the cause set and the grader's vocabulary.
    Reference flags are private packet data. Never use a grader's own flag
    or the reported run verdict to impute them.
    """
    if cause["location"] != "对":
        return False
    if cause["mechanism"] == "如实未定":
        if "cause_decidable" not in link:
            return None
        return not link["cause_decidable"][cause["cause"]]
    return cause["mechanism"] == "对"


def pass_bounds(row, link):
    """Bounds from fixed cause labels. Only missing legacy flags can widen them."""
    if row["extra"]:
        return False, False
    credit = [cause_credit(c, link) for c in row["causes"]]
    return all(c is True for c in credit), all(c is not False for c in credit)


def _parts(folder, rows, ids, shards):
    """Check the merged index against all available partitions, including their owner if registered."""
    files = list(folder.glob("runs-shard*of*.jsonl"))
    if shards is not None and (type(shards) is not int or shards < 1 or bool(files) != (shards > 1)):
        raise ValueError("unexpected shard configuration")
    if not files:
        return
    merged = {digest(row) for row in rows}
    positions = {sid: i for i, sid in enumerate(ids)}
    for path in files:
        match = re.fullmatch(r"runs-shard([1-9][0-9]{0,8})of([1-9][0-9]{0,8})\.jsonl", path.name)
        if not match or path.resolve(strict=True) != path or not path.is_file() or path.stat().st_nlink != 1:
            raise ValueError("invalid shard index")
        k, n = map(int, match.groups())
        if shards is None:
            shards = n
        if n < 2 or k > n or n != shards:
            raise ValueError("unexpected shard number")
        for line in path.read_bytes().splitlines():
            if not line.strip():
                continue
            row = parse_object(line)
            row_id = digest(row)
            if row_id not in merged:
                raise ValueError("shard and merged index disagree")
            merged.remove(row_id)
            if positions and (positions[row["scenario"]] + row["repeat"]) % n + 1 != k:
                raise ValueError("misattributed shard")
    if merged:
        raise ValueError("incomplete shards")


def check_coverage(folder, rows):
    return coverage_config(folder, rows) is not None


def coverage_config(folder, rows):
    """After per-row checks, return the exact checked journal only for a known repeat target."""
    jobs = {(r["scenario"], r["repeat"]) for r in rows}
    if not jobs or len(jobs) != len(rows):
        raise ValueError("missing or duplicate jobs")
    directory = folder / ".batch"
    manifest = directory / "plan.json"
    for path in (directory, manifest, directory / "starts"):
        if path.is_symlink() or path.resolve() != path:
            raise ValueError("linked batch journal")
    if any(directory.glob("ready-*.json")):
        raise ValueError("pending publication")
    plan, tickets = {}, {}
    ids, shards, known = [], None, False
    repeats = max(rep for _, rep in jobs)
    if manifest.exists():
        config = read_response(manifest)
        plan, tickets = config.get("plan"), config.get("tickets")
        if config.get("version") != 2 or not isinstance(plan, dict) or not isinstance(tickets, dict):
            raise ValueError("unsupported batch journal")
        ids, shards = plan.get("ids"), plan.get("shards")
        if not isinstance(ids, list) or not ids or not all(isinstance(s, str) for s in ids):
            raise ValueError("missing planned scenarios")
        if len(set(ids)) != len(ids):
            raise ValueError("duplicate planned scenarios")
        if type(config.get("prior_plan_unknown", False)) is not bool:
            raise ValueError("invalid plan history")
        if "planned_repeats" in config:
            repeats = config["planned_repeats"]
            if type(repeats) is not int or repeats < 1:
                raise ValueError("invalid planned repeats")
            known = config.get("prior_plan_unknown", False) is False and not config.get("legacy")
        # A failed ticket may have been superseded by a successful repeat of the same job.
        if any(
            not isinstance(v, list)
            or len(v) != 3
            or not isinstance(v[0], str)
            or type(v[1]) is not int
            or (v[0], v[1]) not in jobs
            for v in tickets.values()
        ):
            raise ValueError("unresolved dispatch")
    elif any("dispatch" in row for row in rows) or any((directory / "starts").glob("*.json")):
        raise ValueError("missing batch journal")
    observed = {sid for sid, _ in jobs}
    if (
        (ids and set(ids) != observed)
        or len(jobs) != len(observed) * repeats
        or any(not 1 <= rep <= repeats for _, rep in jobs)
    ):
        raise ValueError("incomplete repeat coverage")
    from triage import v4_inputs

    grading_feedback.check_plan(plan, rows, known)
    v4_inputs.check_grading_plan(plan, rows, known, tickets)
    _parts(folder, rows, ids, shards)
    return config if known else None


def plan_digest(config):
    """Bind experiment settings and repeat targets independently of dispatches and spending limits."""
    return digest({"plan": config["plan"], "planned_repeats": config["planned_repeats"]})


def digest(data):
    raw = json.dumps(data, allow_nan=False, sort_keys=True, separators=(",", ":"))
    return sha256(raw.encode("utf8")).hexdigest()


def packet_id(key):
    """Short receipt for accidental cross-packet mixups, not an authenticity signature."""
    return digest({code: {k: v for k, v in row.items() if k != "packet_id"} for code, row in key.items()})[:16]


def check_packet(data, key):
    """A sealed mapping needs a matching grader receipt, including when copied into another folder."""
    bound = any("plan_sha256" in row for row in key.values())
    usage = any("usage_sha256" in row for row in key.values())
    observation = any("observation_sha256" in row for row in key.values())
    sealed = {"packet_id", "index_sha256", "reference_sha256", "plan_known", "cause_decidable"}
    if not (bound or usage or observation) and not any(set(row) & (sealed | grading_feedback.FIELDS) for row in key.values()):
        if isinstance(data, dict) and "packet_id" in data:
            raise ValueError("grade returned for a different packet format")
        return
    expected = packet_id(key)
    if not isinstance(data, dict) or data.get("packet_id") != expected:
        raise ValueError("missing or mismatched grading packet identifier")
    for row in key.values():
        if (
            row.get("packet_id") != expected
            or type(row.get("plan_known")) is not bool
            or (bound and row["plan_known"] != ("plan_sha256" in row))
            or ((usage or observation) and (not bound or not row["plan_known"]))
            or "cause_ids" not in row
        ):
            raise ValueError("incomplete grading packet")
        hashes = ("answer_sha256", "reference_sha256", "index_sha256")
        if "plan_sha256" in row:
            hashes += ("plan_sha256",)
        if usage:
            hashes += ("usage_sha256",)
        if observation:
            hashes += ("observation_sha256",)
        for k in hashes:
            if not isinstance(row.get(k), str) or not re.fullmatch("[a-f0-9]{64}", row[k]):
                raise ValueError("invalid grading packet digest")
