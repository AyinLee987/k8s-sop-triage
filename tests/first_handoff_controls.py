"""Check only the four reviewed literal jq projections on a synthetic EndpointSlice snapshot."""

import argparse
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from first_handoff import _DATA, ADDRESS, KEEP, LABEL, _read

from scripts import drift_metadata_controls as fixtures
from triage import holmes_io
from triage.redecision import require

_FIXED = (
    ("L", LABEL, '.items[] | {name: .metadata.name, svc: .metadata.labels["kubernetes.io/service-name"]}'),
    ("A", KEEP, ".items[] | {name: .metadata.name, addresses: [.endpoints[]?.addresses[]?.ip]}"),
    ("A", ADDRESS, ".items[] | {name: .metadata.name, addresses: [.endpoints[]?.addresses[]?]}"),
    (
        "Z",
        None,
        '.items[] | {name: .metadata.name, svc: .metadata.labels["kubernetes.io/service-name"], addresses: [.endpoints[]?.addresses[]?]}',
    ),
)


def check(source, jq):
    objects = fixtures._objects(False)
    for row, (name, service, ip) in zip(objects, _DATA, strict=True):
        require(row["metadata"] == {"name": name, "labels": {"kubernetes.io/service-name": service}})
        row.update(addressType="IPv4", endpoints=[{"addresses": [ip]}])
    template = fixtures.queries._templates(source)["jq"]
    with fixtures.columns.table._sandbox(jq, query_tools=True) as folder:
        for slot, choice, literal in _FIXED:
            _, expr, expected = _read(slot, choice)
            require(expr == literal)
            params = {**fixtures._request(), "jq_expr": literal}
            data, reads = fixtures.paged._capture(folder, template, params, fixtures._URL, [objects])
            body = holmes_io.parse_object(data)
            require(reads == 1 and not body["notes"])
            if isinstance(expected, str):
                require(body["stderr"] == expected and body["results"] == [])
            else:
                require(not body["stderr"] and holmes_io._same_json(expected, body["results"]))


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--source", type=Path, required=True)
    parser.add_argument("--jq", type=Path, required=True)
    check(**vars(parser.parse_args()))
    print("verified four fixed jq controls")
