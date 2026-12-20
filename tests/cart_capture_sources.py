"""Compare identical Holmes pages when either one of two synthetic readers fails."""

from __future__ import annotations

import argparse
import json
import sys
from collections import Counter
from itertools import product
from pathlib import Path
from types import SimpleNamespace

if not __package__:
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from test_cart_filter import lines

from experiments.business import cart_capture as study
from triage import holmes_io, log_observer
from triage.redecision import require


def _fail(previous_reader, text):
    def reader(api, rows, split, reads):
        source = study._reader(api, rows, split, reads)

        def read(req, previous):
            raw = source._fetch_kubectl_logs(req, previous)
            if previous is not previous_reader:
                return raw
            require(not raw.logs)
            return api.LogResult(logs=[], return_code=1, error=text, has_multiple_containers=False)

        return SimpleNamespace(_fetch_kubectl_logs=read)

    return reader


def _kubectl_rows(api, args, rows):
    label = args["pod_name"] + "/server"
    wire = "\n".join(
        f"[pod/{label}] {study.pinned._at(2000 + n)} {row.content}" for n, row in enumerate(rows)
    )
    parsed = api._parse_kubectl_logs(None, wire)
    require(not parsed.has_multiple_containers and not parsed.error)
    require(study.retained._fields(parsed.logs) == tuple((r.timestamp_ms, label, r.content) for r in rows))
    return parsed.logs


def _compare(api, args, rows, split, reader):
    raw, _ = study._fetch(api, args, rows, split, False, reader=reader)
    observed, note = study._fetch(api, args, rows, split, True, reader=reader)
    require(holmes_io._same_json(raw, observed))
    full = _kubectl_rows(api, args, rows)
    direct, _ = study._fetch(api, args, full, split, False, reader=reader)
    checked, current = study._fetch(api, args, full, split, True, reader=reader)
    require(holmes_io._same_json(direct, raw) and holmes_io._same_json(direct, checked))
    require(holmes_io._same_json(note, current))
    return raw, note


def audit(api):
    batch = lines()
    study.f._check(batch)
    # Nonzero exits can put arbitrary stdout in the error channel, including valid log lines.
    marker = "PRIVATE_PREVIOUS_OUTPUT"
    error = marker + "\n" + study.f._wire(batch, range(len(batch)))
    groups = visible = checks = 0
    paired = Counter()
    for limit, (_, order), selector in product((3, 60), study.trial._orders(), study.trial._SELECTORS):
        args, rendered, count, variants = study._variants(api, batch, order, selector, limit)
        groups += 1
        visible += count
        for key, (rows, split, kept) in variants.items():
            base, ordinary = _compare(api, args, rows, split, study._reader)
            require(base["data"] == rendered and marker not in json.dumps(base))
            checks += 1
            if key == "split":
                require(not ordinary)
                continue
            require(bool(ordinary) == bool(kept))
            for previous in (True, False):
                reply, note = _compare(api, args, rows, 0 if previous else len(rows), _fail(previous, error))
                require(holmes_io._same_json(reply, base))
                checks += 1
                if not previous or not kept:
                    require(note is None)
                    continue
                counts = dict(Counter(study.f._OUTCOMES[i // 4][0] for i in kept))
                require(ordinary["targets"] == count and ordinary["paired"] == counts)
                require(holmes_io._same_json(note, {**ordinary, "previous": "failed"}))
                text = log_observer.describe(note)
                require(marker not in text and "上一" in text and "当前" in text)
                paired[key] += sum(note["paired"].values())
    return {
        "groups": groups,
        "visible_per_variant": visible,
        "identical_replies_per_prefix": checks,
        "previous_failed_pairs": dict(paired),
        "reads_per_arm_per_prefix": checks * 2,
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--source", type=Path, required=True)
    summary = audit(study.pinned._load(parser.parse_args().source))
    require(
        summary
        == {
            "groups": 64,
            "visible_per_variant": 216,
            "identical_replies_per_prefix": 640,
            "previous_failed_pairs": {"all": 216, "one_absent": 152},
            "reads_per_arm_per_prefix": 1280,
        }
    )
    print(json.dumps(summary, sort_keys=True))


if __name__ == "__main__":
    main()
