"""Reopen one private investigation from a locally prepared review batch."""

from __future__ import annotations

import re
from pathlib import Path

from triage.holmes_io import read_response
from triage.reviewer import digest, packet
from triage.trajectory import review


def _linked(path):
    # Check the directory chain before following it, including Windows junctions.
    for part in (*reversed(path.parents), path):
        if part.is_symlink() or (hasattr(part, "is_junction") and part.is_junction()):
            return True
    return False


def _read(source, batch, ticket):
    if not isinstance(source, Path) or not isinstance(batch, Path):
        return None
    if type(ticket) is not str or not re.fullmatch(r"[a-f0-9]{32}", ticket):
        return None
    # Use the exact single-file and directory rules from preparation. Never
    # append a name supplied by the index or a ticket to a filesystem path.
    from scripts.trajectory_review import sources

    index = batch / "local" / "index.json"
    if _linked(index) or not index.is_file() or _linked(source):
        return None
    entry = read_response(index)[ticket]
    files = {p.name: p for p in sources(source)}
    selected = files[entry["source"]]
    if _linked(selected):
        return None
    raw = read_response(selected)
    if digest(raw) != entry["record_digest"] or packet(review(raw), ticket)["digest"] != entry["digest"]:
        return None
    return raw


def load(source: Path, batch: Path, ticket: str) -> dict:
    """Recheck the record and ticket-bound screening digests before returning private data."""
    try:
        record = _read(source, batch, ticket)
    except Exception:  # noqa: BLE001 - Do not disclose private parser or filesystem errors.
        record = None
    # Leave the handler first so the private error is not chained.
    if record is None:
        raise ValueError("cannot verify local review source")
    return record
