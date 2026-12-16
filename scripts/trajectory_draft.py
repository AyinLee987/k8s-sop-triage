"""Materialize private text-only previews. Recompute patches from each original review source."""

from __future__ import annotations

import argparse
import json
import re
import stat
import sys
from pathlib import Path

if not __package__:
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from scripts.trajectory_review import _route_conflict, sources, write
from triage import sample_match, wording
from triage.holmes_io import read_response
from triage.reviewer import digest


def _checked(directory):
    for part in (directory, *directory.parents):
        try:
            info = part.lstat()
        except FileNotFoundError:
            continue
        if part.is_symlink() or getattr(info, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT:
            raise ValueError("unexpected linked review path")
    return directory


def _blocked(raw, entry, folder):
    """The local warning can only veto edits. Never use it to supply a private matrix."""
    registered = "route_conflict_digest" in entry
    if not raw.get("route_counts"):
        if registered:
            raise ValueError("unexpected route sample warning")
        return False
    path = _checked(folder / "sample.json")
    if not registered and not path.exists():
        return False
    if not path.is_file() or path.stat().st_size > 1_000_000:
        raise ValueError("invalid local sample")
    saved = read_response(path)
    conflict = _route_conflict(raw, saved)
    if not registered and not conflict:
        return False
    checksum = digest(saved)
    if (
        not conflict
        or checksum != entry.get("route_conflict_digest")
        or checksum != digest(sample_match._missing(raw, saved["reason"]))
    ):
        raise ValueError("inconsistent route sample warning")
    return True


def verified_previews(src, batch, *, sample_dir=None):
    """Return private, recomputed previews only after verifying the whole input batch."""
    local = _checked(batch / "local")
    index = read_response(local / "index.json")
    summary = read_response(local / "summary.json")
    files = {f.name: f for f in sources(_checked(src))}
    if (
        type(summary.get("runs")) is not int
        or type(summary.get("wording_notes")) is not int
        or summary["runs"] != len(index)
        or len(files) != len(index)
        or set(files) != {e.get("source") for e in index.values() if isinstance(e, dict)}
    ):
        raise ValueError("not the same review set")
    proposals = {}
    for ticket, entry in index.items():
        if not re.fullmatch("[a-f0-9]{32}", ticket):
            raise ValueError("invalid local ticket")
        raw = read_response(files[entry["source"]])
        if digest(raw) != entry.get("record_digest"):
            raise ValueError("review source changed")
        path = _checked(local / ticket / "wording.json")
        if not path.parent.is_dir():
            raise ValueError("missing review folder")
        proposal = read_response(path) if path.exists() else None
        conflict = _blocked(raw, entry, path.parent)
        matrix = None
        if sample_dir is not None:
            _checked(sample_dir / digest(raw) / "sample.json")
            result = sample_match.restore(sample_dir, raw)
            if not conflict and _route_conflict(raw, result):
                raise ValueError("new route sample conflict")
            if not conflict:
                matrix = result.get("matrix")
        if preview := wording.preview(raw, proposal, matrix=matrix, route_conflict=conflict):
            proposals[ticket] = preview
    if len(proposals) != summary.get("wording_notes"):
        raise ValueError("missing wording draft or incomplete batch")

    return index, proposals


def materialize(src, batch, out, *, sample_dir=None):
    index, proposals = verified_previews(src, batch, sample_dir=sample_dir)
    # Validate the whole batch before creating the output directory. No path comes from model text.
    _checked(out).mkdir(parents=True, exist_ok=False)
    for ticket, preview in proposals.items():
        write(out / f"{ticket}.json", preview)
    overview = {
        "reports": len(proposals),
        "fields": sum(len(p["fields"]) for p in proposals.values()),
        "files": {index[k]["source"]: f"{k}.json" for k in proposals},
    }
    write(out / "index.json", overview)
    return overview


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("source", type=Path, help="The original learning input(s) or incident")
    parser.add_argument("--batch", type=Path, required=True, help="Directory produced by trajectory_review")
    parser.add_argument("--sample-dir", type=Path, help="Original private sample directory, when applicable")
    parser.add_argument("--out", type=Path, required=True, help="New directory for sensitive local previews")
    args = parser.parse_args(argv)
    try:
        result = materialize(args.source, args.batch, args.out, sample_dir=args.sample_dir)
    except (ValueError, OSError, TypeError, KeyError, OverflowError, RecursionError):
        parser.exit(2, "Review, source or sample mismatch, or output unavailable. Use a fresh directory.\n")
    print(json.dumps({k: result[k] for k in ("reports", "fields")}))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
