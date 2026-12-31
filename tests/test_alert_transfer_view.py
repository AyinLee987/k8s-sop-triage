from scripts import alert_transfer_view as v


def test_report():
    assert v.r.t.DOC.with_suffix(".html").read_text(encoding="utf8") == v.render()


def test_compare_count():
    from scripts import alert_transfer_check as c

    rows = [
        (9, "a", 10_000_000, 50, "a", "/svc.X/Get"),
        (9, "b", 11_000_000, 1, "a", "/svc.X/Get"),
        (9, "c", 12_000_000, 200, "a", "/svc.X/Get"),
        (0, "d", 12_000_000, 0, "a", "/svc.Y/Get"),
        (None, "e", 13_000_000, 0, "a", "/svc.Y/Get"),
    ]
    cut, data = c._case(
        [
            (status, k, start + 10**15, duration, service, op)
            for status, k, start, duration, service, op in rows
        ],
        ["x", "y", "a"],
    )
    assert cut == 10**9 + 13 and data["traffic"]["votes"] == {"x": 3, "y": 1}
