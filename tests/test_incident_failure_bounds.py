"""Cumulative equality is directional. A withheld counter cannot fix an endpoint."""

import pytest

from scripts import incident_failure_bounds as r


def row(t, n, bad, all_routes=False):
    method, path = ("", "Aggregated") if all_routes else ("POST", "/cart/checkout")
    return f"2026-01-01T00:00:{t:02d}Z " + r.locust._format(
        method,
        path,
        str(n),
        f"{bad}({(100 * bad / n if n else 0):.2f}%)",
        "0",
        "0",
        "0",
        "0",
        "0.00",
        "0.00",
    )


a0 = row(0, 0, 0, True)
c1 = row(1, 5, 3)
a1 = row(2, 50, 3, True)
BASE = f"{a0}\n{c1}\n{a1}"
C = c1 + "\n" + row(5, 15, 7)
A = "\n".join([a0, a1, row(6, 100, 7, True)])


def test_both_needed():
    assert r.bound(BASE) is None
    assert r.bound(BASE, C) is None
    assert r.bound(BASE, None, A) == (0, 4)
    assert r.bound(BASE, C, A) == (0, 0)


def test_route_observed_later():
    later = c1 + "\n" + row(7, 15, 7)
    assert r.bound(BASE, later, A) == (0, 4)
    after = c1 + "\n" + row(7, 15, 6)
    assert r.bound(BASE, after, A) == (1, 4)


def test_interleaved():
    after = C + "\n" + row(8, 17, 9)
    mid = "\n".join([a0, a1, row(6, 100, 10, True)])
    assert r.bound(BASE, after, mid) == (1, 3)


@pytest.mark.parametrize(
    "line",
    [
        row(1, 2, 1),
        row(9, 4, 4),
        row(10, 16, 5),
        row(10, 16, 9),
        "bad /cart/checkout",
        row(10, 19, 9).replace("POST", "GET "),
    ],
)
def test_reject_reset_or_invalid(line):
    with pytest.raises(ValueError):
        r.bound(BASE, C + "\n" + line, A)


def test_inconsistent_endpoints():
    with pytest.raises(ValueError):
        r.bound(BASE, C, "\n".join([a0, a1, row(6, 100, 4, True)]))
    with pytest.raises(ValueError):
        r.bound(BASE, C.replace("00:00:01", "00:00:02"), A)


def test_needs_same_visible_initial_epoch():
    with pytest.raises(ValueError):
        r.bound(c1 + "\n" + a1, C, A)


def test_actual_page_selection(monkeypatch):
    from triage import incident_pages as pages

    def stamped(t, line):
        return f"2026-01-01T00:00:{t:02d}Z " + line

    def counter(method, path, n, failed=0):
        return r.locust._format(
            method,
            path,
            str(n),
            f"{failed}({failed / n * 100:.2f}%)",
            "0",
            "0",
            "0",
            "0",
            "0.00",
            "0.00",
        )

    start = stamped(0, "Starting Locust 2.33.2")
    pre = [
        start,
        stamped(0, r.locust._HEADER),
        a0,
        stamped(1, r.locust._HEADER),
        c1,
        a1,
    ]
    block = [
        r.locust._HEADER,
        r.locust._BAR,
        counter("GET", "/", 73),
        counter("GET", "/cart", 1),
        counter("POST", "/cart", 1),
        counter("POST", "/cart/checkout", 15, 7),
        *[counter("GET", f"/product/{i:010d}", 1) for i in range(9)],
        counter("POST", "/setCurrency", 1),
        r.locust._BAR,
        counter("", "Aggregated", 100, 7),
    ]
    monkeypatch.setattr(pages, "LIMIT_BYTES", len("\n".join(pre).encode()) + 60)
    page = "\n".join([*pre, *[stamped(i + 4, l) for i, l in enumerate(block)]])
    pod = "loadgenerator-demo"
    source = {
        "logs": {pod + " main": page},
        "resources": {
            "pods": [
                {
                    "metadata": {"name": pod},
                    "spec": {"containers": [{"name": "main"}]},
                    "status": {
                        "containerStatuses": [
                            {
                                "name": "main",
                                "ready": True,
                                "restartCount": 0,
                                "state": {
                                    "running": {"startedAt": "2025-12-31T23:59:59Z"}
                                },
                            }
                        ]
                    },
                }
            ]
        },
    }
    calls = []
    for i, kind in enumerate(
        (None, "findings", "/cart/checkout", "Aggregated", "report"), 1
    ):
        if kind in ("findings", "report"):
            args = {"stage": kind}
            tool = "handoff"
            body = "ok"
        else:
            args = {"command": "logs " + pod}
            if kind:
                args["include"] = kind
            tool = "inspect"
            ok, body = pages.query(source, args)
            assert ok
        calls.append(
            ({"issued": i, "tool": tool, "arguments": args, "ok": True}, body, i)
        )
    result = r.experiment(source, calls)
    assert result["latest"] == [[15, 7], [100, 7]]
    assert [arm["other_failure_bounds"] for arm in result["arms"]] == [
        None,
        None,
        [0, 4],
        [0, 0],
    ]
    source["resources"]["pods"][0]["status"]["containerStatuses"][0]["restartCount"] = 1
    with pytest.raises(ValueError):
        r.experiment(source, calls)
