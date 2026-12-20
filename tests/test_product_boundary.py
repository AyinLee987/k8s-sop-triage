import json

import pytest
from test_product_page import page
from test_product_review import events, log_bytes

from experiments.business import product_boundary as pb


def test_only_one_field_distinguishes_calls():
    left, right = (pb.materials(t, True) for t in ("list", "detail"))
    assert [k for k, v in left.items() if v != right[k]] == ["L7"]
    assert left["L7"][0] == right["L7"][0]
    assert left["L7"][1] == pb.PLAIN and right["L7"][1] == pb.WRAPPED
    hidden = pb.materials("list", False)
    assert hidden == pb.materials("detail", False)
    assert hidden["L7"][1] is None
    assert hidden["L3"][1] == pb.WRAPPED and hidden["L11"][1] == pb.PLAIN
    for invalid in (pb.PLAIN + " extra", "wrong", pb.WRAPPED, pb.PLAIN + "\n"):
        with pytest.raises(ValueError):
            pb._normalized(invalid)


def synthetic(root):
    rows = []
    for i, (case, (method, calls)) in enumerate(pb.TRIALS.items()):
        rid = f"11111111-1111-4000-a222-00000000000{i}"
        body = page(pb._SESSION, (), request=rid).encode()
        error = pb.PLAIN if method == pb.LIST else pb.WRAPPED.replace("<item>", "PRIVATE123")
        batch = events(body, error)
        for e in batch:
            e.update({"http.req.id": rid, "session": pb._SESSION})
        (root / (case + ".jsonl")).write_bytes(log_bytes(batch))
        (root / (case + ".html")).write_bytes(body)
        rows.append(
            {
                "case": case,
                "http_status": 200,
                "displayed": 0,
                "get_product": calls,
                "observed_failure": [f"/hipstershop.{method} Unavailable"],
            }
        )
    return rows


def test_measure_join_and_independent_observer(tmp_path):
    rows = synthetic(tmp_path)
    result = pb.measure(tmp_path, rows)
    assert result["requests"] == 4
    assert [x["get_product"] for x in result["targets"]] == [1, 6]
    assert all(v not in json.dumps(result) for v in (pb._SESSION, "PRIVATE123", "11111111", "desc ="))
    rows[1]["observed_failure"] = rows[0]["observed_failure"]
    with pytest.raises(ValueError, match="client observation"):
        pb.measure(tmp_path, rows)


def test_unexpected_error_must_not_reach_the_display(tmp_path):
    rows = synthetic(tmp_path)
    path = tmp_path / "recommendation_error.jsonl"
    path.write_bytes(path.read_bytes().replace(b"upstream unavailable", b"private"))
    with pytest.raises(ValueError, match="raw error"):
        pb.measure(tmp_path, rows)
