import json

import pytest

from scripts import retrans_visibility as m


def page(n, *, extra="", scope="boutique"):
    tags = f'namespace="{scope}",pod="test",id="cg",container=""'
    lines = [f"{m.pm.USAGE}{{{tags}}} 1 {n}"]
    lines.extend(f'{name}{{{tags},interface="eth0"}} {n} {n}' for name in (m.RX, m.TX))
    return "\n".join(lines) + "\n" + extra


def target(n, val=0, extra=""):
    return f'{m.FAMILY}{{tcp_state="retranssegs",namespace="boutique",pod="test",id="cg"{extra}}} {val} {n}\n'


def test_missing_metadata_zero_and_other_candidates():
    meta = f"# TYPE {m.FAMILY} gauge\n# HELP {m.FAMILY} test\n"
    text = page(1, extra=meta + 'other{state="RetransSeGs"} 0\n')
    c, rows = m.scan(text, {"test"})
    assert c["help"] == c["type"] == c["other_retrans_samples"] == 1
    assert c["family"] == c["retranssegs"] == len(rows["test", m.FAMILY]) == 0
    result = m.compare(text, page(4), {"app": ("test",)})
    assert not result["tool_accepts_family"]
    assert result["pods"]["app"]["packet_table_matches"] is True
    assert result["pods"]["app"]["retranssegs"] == {"rows": [0, 0], "state": "missing"}
    result = m.compare(
        page(1, extra=target(1)), page(4, extra=target(4)), {"app": ("test",)}
    )
    assert result["pods"]["app"]["retranssegs"]["delta"] == 0
    assert "test" not in json.dumps(result)
    assert m.FAMILY not in m.pm.parse(page(1, extra=target(1)), "boutique")["test"]


@pytest.mark.parametrize(
    "second,state",
    [
        (target(10, 5), "ok"),
        (target(9, 5), "time"),
        (target(10, 0), "reset"),
        (target(10, 2, ',source="new"'), "source"),
        (target(10, "NaN"), "invalid"),
        (target(10, 3) * 2, "ambiguous"),
        (target(10).replace("boutique", "unknown"), "missing"),
        (target(10).replace("retranssegs", "outsegs"), "missing"),
    ],
)
def test_pair(second, state):
    r = m.compare(
        page(9, extra=target(9, 1)), page(10, extra=second), {"app": ("test",)}
    )
    tcp = r["pods"]["app"]["retranssegs"]
    assert tcp["state"] == state
    assert tcp.get("delta") == (4 if state == "ok" else None)


@pytest.mark.parametrize(
    "text",
    [
        page(1).strip(),
        page(1, extra="error\n"),
        "ok 0\n",
        page(1, extra='foo{a="",a=""} 2\n'),
    ],
)
def test_failed_control(text):
    with pytest.raises(ValueError):
        m.scan(text, {"test"})


def test_churn(monkeypatch):
    responses = iter([1, 1, 1, 2])
    monkeypatch.setattr(m, "snapshot", lambda run: next(responses))
    monkeypatch.setattr(m.time, "sleep", lambda s: None)
    with pytest.raises(ValueError, match="after second"):
        m.collect(lambda *a: page(1))
