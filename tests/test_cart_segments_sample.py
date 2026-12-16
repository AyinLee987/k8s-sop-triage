"""Check the static replay input without requiring .NET or a checkout of the upstream source."""

import json
from hashlib import sha256
from pathlib import Path

import pytest

from experiments.business import cart_segments_capture

SAMPLE = Path(cart_segments_capture.__file__).with_name("cart_segments_sample.json")
DIGEST = "f0a3e16a9f7a321a38a0ee2b3b2d8738a132012e964dcf7e2f93c69586922c25"


def test_sample_matches_pinned_capture_one_request_per_line():
    lines = SAMPLE.read_bytes().splitlines()
    rows = cart_segments_capture.validate(b"CART_SEGMENTS=" + b"".join(lines))
    assert len(rows) == 12
    assert [json.loads(line.removesuffix(b",")) for line in lines[1:-1]] == rows
    canonical = json.dumps(rows, sort_keys=True, separators=(",", ":")).encode("ascii")
    assert sha256(canonical).hexdigest() == DIGEST


def test_sample_rejects_added_provenance_and_relabelled_challenges():
    payload = b"".join(SAMPLE.read_bytes().splitlines())
    for altered in (
        payload.replace(b'{"rows":', b'{"source":"local","rows":', 1),
        payload.replace(b'"G01"', b'"S10"', 1),
        payload.replace(b'"G03"', b'"G03","cause":"write"', 1),
    ):
        with pytest.raises(ValueError):
            cart_segments_capture.validate(b"CART_SEGMENTS=" + altered)
