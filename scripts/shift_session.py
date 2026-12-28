"""Bind the existing three-receipt CLI audit to the handoff reader only."""

from importlib.util import module_from_spec, spec_from_file_location
from pathlib import Path

from triage import shift_receipt


def _protocol():
    # Keep the ordinary route and majority protocols intact for parallel runs.
    path = Path(__file__).resolve().with_name("majority_session.py")
    spec = spec_from_file_location("_shift_session", path)
    if spec is None or spec.loader is None:
        raise ImportError("missing session protocol")
    session = module_from_spec(spec)
    spec.loader.exec_module(session)
    session.route_receipt = shift_receipt
    return session


_session = _protocol()


def one(folder: Path, prompt: str, replies: list, shape: dict, *, audit: bool):
    """Return three registrations and a final object, or None, together with proof."""
    return _session.one(folder, prompt, replies, shape, audit=audit, route=True)
