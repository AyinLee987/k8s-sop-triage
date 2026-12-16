"""Portable fingerprints for the V4 questions and manifests selected by a batch.

These values attest input equality at the time of each check. They are not
a snapshot of cluster state, a signature, or a lock on the checkout.
"""

from __future__ import annotations

import re
import stat
from hashlib import sha256
from pathlib import Path

from triage import experiment_identity, grading
from triage.boutique import (
    AMBIENT_FILE,
    BASELINE_FILE,
    NOISE_CONFIG,
    NOISE_WORKLOADS,
    choose_noise,
)

PLAN = "v4_inputs_v1"
RECEIPT = "v4_input_sha256"


def selected(sc):
    if sc.get("app") != "boutique":
        return False
    bank = sc.get("bank")
    # Lifecycle uses int(bank) >= 4 to select background manifests. A coerced
    # version such as 4.1 must never silently fall back to unbound operation.
    if int(bank or 0) < 4:
        return False
    _require(str(bank) == "4")
    return True


def _require(ok):
    if not ok:
        raise ValueError("unsupported V4 experiment inputs")


def _contents(root, relative):
    """Read only paths constructed from fixed names and checked IDs. Normalize text line endings."""
    _require(stat.S_ISDIR(experiment_identity._mode(root)))
    parts = relative.split("/")
    _require(all(re.fullmatch("[A-Za-z0-9_.-]+", part) and part not in {".", ".."} for part in parts))
    path = root
    for name in parts[:-1]:
        path = path / name
        _require(stat.S_ISDIR(experiment_identity._mode(path)))
    path = path / parts[-1]
    _require(stat.S_ISREG(experiment_identity._mode(path)))
    return sha256(path.read_text(encoding="utf8").encode("utf8")).hexdigest()


def _manifests(sid, sc):
    """Accept the generated network injector only. Never resolve an arbitrary argument as a filename."""
    name = f"scenarios/netem/injector-boutique-v4-{sid}.yaml"
    files = {AMBIENT_FILE, BASELINE_FILE}
    for phase in ("inject", "reset"):
        steps = sc.get(phase, [])
        _require(isinstance(steps, list))
        for step in steps:
            _require(isinstance(step, dict))
            if "sleep" in step:
                _require("kubectl" not in step)
                continue
            args = step.get("kubectl")
            _require(isinstance(args, list) and args and all(isinstance(s, str) for s in args))
            if args == ["apply", "-f", "{repo}/" + name]:
                files.add(name)
                continue
            for arg in args:
                _require(
                    "{repo}" not in arg
                    and "{lab}" not in arg
                    and "{lab_k8s}" not in arg
                    and not arg.startswith(
                        ("-f", "-k", "--filename", "--kustomize", "--from-file", "--patch-file")
                    )
                )
    return files


def _json_keys(item):
    """YAML can produce non-string keys. Never hash them as aliases of JSON string keys."""
    if isinstance(item, dict):
        for key, value in item.items():
            _require(isinstance(key, str))
            _json_keys(value)
    elif isinstance(item, list):
        for value in item:
            _json_keys(value)
    else:
        _require(item is None or type(item) in (bool, str, int, float))


def definition(sc):
    _json_keys(sc)
    return grading.digest(sc)


def _population(mode, catalog, file_hash):
    if mode in ("", "none"):
        return []

    by_id = {}
    for item in catalog:
        name = item["id"]
        if name in NOISE_WORKLOADS:
            _require(name not in by_id)
            by_id[name] = item
    names = list(by_id) if mode == "random" else mode.split(",")
    _require(names and len(set(names)) == len(names) and set(names) <= by_id.keys())
    population = []
    for name in names:
        filename, _ = NOISE_WORKLOADS[name]
        files = ["scenarios/noise/" + f for f in (NOISE_CONFIG, filename)]
        value = {"definition": definition(by_id[name]), "files": {f: file_hash(f) for f in files}}
        population.append({"id": name, "sha256": grading.digest(value)})
    return population


def capture(repo: Path, scenarios, ids, mode, catalog):
    """Read common files once per capture. A larger repeat target does not change the plan."""
    hashes = {}

    def file_hash(name):
        if name not in hashes:
            hashes[name] = _contents(repo.absolute(), name)
        return hashes[name]

    try:
        cases = {}
        for sid in ids:
            sc = scenarios[sid]
            if not selected(sc):
                continue
            _require(sid not in cases and sc["id"] == sid and re.fullmatch(r"[A-Za-z0-9_][A-Za-z0-9_-]*", sid))
            files = {f: file_hash(f) for f in sorted(_manifests(sid, sc))}
            cases[sid] = {"definition": definition(sc), "manifests": grading.digest(files)}
        if not cases:
            return None
        return {"cases": cases, "noise": _population(mode, catalog, file_hash)}
    except (OSError, AttributeError, TypeError, ValueError, KeyError, OverflowError, RecursionError):
        raise ValueError("cannot fingerprint selected V4 experiment inputs") from None


def valid_digest(value):
    return isinstance(value, str) and re.fullmatch("[a-f0-9]{64}", value) is not None


def validate(binding):
    """Validate the portable representation without requiring the current checkout or YAML parser."""
    _require(isinstance(binding, dict) and binding.keys() == {"cases", "noise"})
    cases, noise = binding["cases"], binding["noise"]
    _require(isinstance(cases, dict) and cases and isinstance(noise, list))
    for sid, entry in cases.items():
        _require(isinstance(sid, str) and re.fullmatch(r"[A-Za-z0-9_][A-Za-z0-9_-]*", sid))
        _require(
            isinstance(entry, dict)
            and entry.keys() == {"definition", "manifests"}
            and all(valid_digest(h) for h in entry.values())
        )
    seen = set()
    for row in noise:
        _require(isinstance(row, dict) and row.keys() == {"id", "sha256"} and valid_digest(row["sha256"]))
        name = row["id"]
        _require(isinstance(name, str) and name in NOISE_WORKLOADS and name not in seen)
        seen.add(name)


def job(binding, sid, noise_ids):
    """Derive a pilot receipt from just this case and the ordered, already drawn noises."""
    if binding is None:
        return None
    validate(binding)
    if sid not in binding["cases"]:
        return None
    by_id = {row["id"]: row for row in binding["noise"]}
    _require(isinstance(noise_ids, list) and all(isinstance(name, str) for name in noise_ids))
    _require(
        bool(noise_ids) == bool(by_id)
        and len(set(noise_ids)) == len(noise_ids)
        and set(noise_ids) <= by_id.keys()
    )
    return grading.digest({PLAN: binding["cases"][sid], "noise": [by_id[name] for name in noise_ids]})


def matches(record, expected):
    """Unbound and failed runs must omit the receipt, including explicit nulls."""
    if expected is None:
        return RECEIPT not in record
    return valid_digest(expected) and record.get(RECEIPT) == expected


def registered(plan):
    """Read the stored selection without consulting a possibly changed local catalog."""
    if PLAN not in plan:
        return None
    binding = plan[PLAN]
    validate(binding)
    ids, mode = plan.get("ids"), plan.get("noise")
    _require(isinstance(ids, list) and all(isinstance(sid, str) for sid in ids))
    _require(binding["cases"].keys() <= set(ids) and isinstance(mode, str))
    names = [row["id"] for row in binding["noise"]]
    if mode == "random":
        _require(bool(names))
    else:
        _require(names == ([] if mode in ("", "none") else mode.split(",")))
    return binding


def check_row(binding, mode, row):
    """Reproduce each ordered draw, including failed attempts. Never trust a row to pick its own subset."""
    sid = row["scenario"]
    expected = None
    if binding is not None and sid in binding["cases"]:
        repeat = row["repeat"]
        _require(type(repeat) is int and repeat >= 1)
        draw = choose_noise(mode, sid, repeat, binding["noise"], boutique=True)
        _require(row.get("noise") == draw)
        if not row.get("error"):
            expected = job(binding, sid, draw)
    _require(matches(row, expected))
    return expected


def check_grading_plan(plan, rows, known, tickets):
    """Only a complete registered V4 plan can justify input-bound grading records."""
    binding = registered(plan)
    if binding is not None:
        _require(known and set(plan["ids"]) == binding["cases"].keys())
    for row in rows:
        if binding is not None:
            ticket = row.get("dispatch")
            _require(isinstance(ticket, str) and re.fullmatch("[0-9a-f]{32}", ticket))
            _require(isinstance(row.get("cluster"), str))
            _require(tickets.get(ticket) == [row["scenario"], row["repeat"], row["cluster"]])
            _require(not row.get("error") and valid_digest(row.get("answer_sha256")))
        check_row(binding, plan.get("noise"), row)


def check_answer(data, row, scenario, plan):
    """Compare the exact definitions used for the packet. Do not reopen historical environment files."""
    binding = registered(plan)
    if binding is None:
        _require(RECEIPT not in data and RECEIPT not in row)
        return
    sid = row["scenario"]
    _require(sid in binding["cases"] and selected(scenario) and scenario.get("id") == sid)
    _require(binding["cases"][sid]["definition"] == definition(scenario))
    expected = check_row(binding, plan["noise"], row)
    _require(expected is not None and matches(data, expected))


def check_link(row, link):
    """Older keys can lack receipts. New input-bound answers require all three private digests."""
    if RECEIPT in row:
        _require(link.get("plan_known") is True)
        _require(all(valid_digest(link.get(field)) for field in ("answer_sha256", "index_sha256", "plan_sha256")))
