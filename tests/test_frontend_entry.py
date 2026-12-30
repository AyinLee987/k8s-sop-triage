"""A local entry interval must be inside the same request and match its method."""

from types import SimpleNamespace

from scripts import frontend_entry as c


def steps():
    req = SimpleNamespace(
        path="/cart",
        method="GET",
        session="session",
        request_id="req",
        end_ns=180 * c.MS,
        took_ms=180,
    )
    tagged = {
        "http.req.path": req.path,
        "http.req.method": req.method,
        "http.req.id": req.request_id,
        "session": req.session,
    }
    rows = [
        (i, tagged | {"message": v, "timestamp": f"1970-01-01T00:00:00.{ms:03d}Z"})
        for i, (v, ms) in enumerate(
            [(c.BEGIN, 0), ("view user cart", 70), (c.f._DONE, 180)]
        )
    ]
    return req, rows


def test_marker_same_actor_and_inside_duration():
    req, rows = steps()
    text = c.MARKS[c.route(req)]
    assert c.elapsed(rows, text, req, 0) == (70 * c.MS, 180 * c.MS)
    assert c.elapsed(rows + [rows[1]], text, req, 0) is None
    assert c.elapsed(rows, text, req, 1) is None
    assert c.elapsed(rows, c.MARKS[1], req, 0) is None
    rows[1][1]["session"] = "other"
    assert c.elapsed(rows, text, req, 0) is None


def test_require_order_time_and_origin():
    req, rows = steps()
    assert c.elapsed(rows, "view user cart", req, None) is None
    rows[1] = (4, rows[1][1])
    assert c.elapsed(rows, "view user cart", req, 0) is None
    rows[1] = (1, rows[1][1] | {"timestamp": "1970-01-01T00:00:00.205Z"})
    assert c.elapsed(rows, "view user cart", req, 0) is None


def test_threshold_exact_and_missing():
    stats = c.summarize(
        [(50 * c.MS, 230 * c.MS), (50 * c.MS, 180 * c.MS), (100 * c.MS, 150 * c.MS)], 4
    )
    assert stats["missing"] == 1 and stats["slow"] == 2
    assert stats["50"] == [3, 2, 1]
    assert stats["100"] == [1, 0, 0]
    assert c.summarize([], 4)["max_ns"] is None


def test_complete_archives():
    data = c.check()
    assert len(data) == 12
    labs = [row for k, row in data.items() if k[0].isdigit()]
    assert sum(r["get"]["matched"] for r in labs) == 2187
    assert sum(r["get"]["50"][0] for r in labs) == 2
    assert data["250FV01"]["get"]["50"] == [2, 2, 0]
    assert data["201FV01"]["get"]["50"] == [0, 0, 0]
    assert data["FL04-r2"]["get"]["missing"] == 54
