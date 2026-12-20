import json
import re
from collections import Counter
from types import SimpleNamespace

import pytest

from scripts import cart_write_filter_audit as audit


def _row(key="k", method="POST", path="/cart", status=302, **kwargs):
    return {
        "http.req.id": key,
        "http.req.method": method,
        "http.req.path": path,
        "message": "request complete",
        "http.resp.status": status,
        "http.resp.took_ms": 8,
        **kwargs,
    }


def _matches(line):
    return bool(re.search(audit.OPTIONS["fields"], line, re.IGNORECASE))


def test_field_order_spaces_slash_and_http_failures():
    for status in (302, 400, 500):
        row = _row(status=status)
        for items in (list(row.items()), list(reversed(row.items()))):
            for sep in ((",", ":"), (", ", " : ")):
                for path in ("/cart", r"\/cart"):
                    line = json.dumps(dict(items), separators=sep).replace("/cart", path)
                    assert _matches(line)
                    assert audit._target(line) == ("k", status)


@pytest.mark.parametrize(
    "change",
    [
        {"path": "/cart/checkout"},
        {"method": "GET"},
        {"method": "post"},
        {"message": "request started"},
        {"path": "/Cart"},
        {"path": "/cart?x"},
    ],
)
def test_other_routes_are_not_completions(change):
    line = json.dumps(_row(**change))
    assert not _matches(line) and not audit._target(line)


def test_not_a_json_validator():
    decoy = json.dumps({"inner": _row()})
    assert _matches(decoy) and not audit._target(decoy)
    escaped = json.dumps(_row()).replace("POST", r"P\u004fST")
    assert not _matches(escaped) and audit._target(escaped)
    for line in ("POST /cart", "{", "request complete", json.dumps(_row(status=True))):
        with pytest.raises(ValueError):
            audit._target(line)


def _filter(rows, args):
    selected = [r for r in rows if re.search(args.filter, r.content, re.IGNORECASE)]
    return selected[-(args.limit or len(rows)) :], len(selected), False, False, len(rows) - len(selected), 0


API = SimpleNamespace(FetchPodLogsParams=SimpleNamespace, StructuredLog=SimpleNamespace, filter_logs=_filter)


def test_tail_and_repeat_keep_case_distinct_from_row_counts():
    hits = [json.dumps(_row(str(i), status=500 if not i else 302)) for i in range(21)]
    noise = [json.dumps(_row(str(i + 21), method="GET")) for i in range(20)]
    pages = [
        ("first", hits + noise),
        ("first", hits[:1]),
        ("second", hits[:1]),
        ("third", noise),
        ("lost", []),
    ]
    result = audit.compare(API, pages, Counter())
    assert result["input"] == {
        "pages": 5,
        "rows": 63,
        "target_pages": 3,
        "targets": 23,
        "unique": 22,
        "other_status": 2,
        "target_runs": 2,
    }
    fields = result["queries"]["fields"]
    assert (
        fields["all"]
        == fields["120"]
        == {"hits": 23, "shown": 23, "any": 3, "full": 3, "unique": 22, "other_status": 2}
    )
    assert fields["20"] == {"hits": 22, "shown": 22, "any": 3, "full": 2, "unique": 22, "other_status": 2}
    assert result["queries"]["path"]["20"]["any"] == 2
    assert result["queries"]["literal"]["all"]["hits"] == 0
    assert "http.req" not in json.dumps(result)
    with pytest.raises(ValueError):
        audit.compare(API, [("first", hits), ("first", [json.dumps(_row("0"))])], Counter())
    with pytest.raises(ValueError):
        audit.select(API, hits, "dynamic.*", 20)


def test_generated_controls():
    audit.controls(API)
