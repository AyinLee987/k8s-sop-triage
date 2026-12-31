"""The initial Pod table is neither a deployment limit nor a probe result."""

import hashlib

import pytest

from scripts import pod_window as w


def test_issued_projection():
    data = w.verified()
    rows = [x for row in data.values() for x in row["rows"]]
    assert len(data) == 11 and len(rows) == 164
    assert all(x["bound"] for x in rows)
    assert not any(row["counter_marker"] for row in data.values())
    assert sum(x["periods"] is None for x in rows) == 1
    assert sum(x["endpoints_ms"] == w.MISALIGNED for x in rows) == 11


def test_inventory_identity():
    def key(v):
        return hashlib.sha256(v.encode()).hexdigest()

    pod = "foo-aaaaaaaa-12345"
    record = {"pod": key(pod), "uid": key("x"), "service": "foo"}
    rows = {i: {"data": {"rows": [record.copy()]}} for i in ("start", "end")}
    live = {
        pod: {
            "metadata": {"uid": "x", "labels": {"app": "foo"}},
            "status": {"phase": "Running"},
        }
    }
    assert w.bound("foo", pod, rows, live)
    assert not w.bound("foo", pod, rows, {})
    rows["end"]["data"]["rows"][0]["uid"] = key("other")
    assert not w.bound("foo", pod, rows, live)


def test_endpoint_groups():
    line = "第 1、3 行  1970-01-01T00:00:00.100Z 至 1970-01-01T00:00:00.200Z"
    values = w.intervals(line + "\n第 2 行  " + w.MISALIGNED, 4, 0.5)
    assert values == {1: [-400, -300], 2: w.MISALIGNED, 3: [-400, -300]}
    for bad in (
        line + "\n" + line,
        line.replace("、3", "、5"),
        line.replace(".200", ".099"),
    ):
        with pytest.raises(ValueError):
            w.intervals(bad, 4, 0.5)


@pytest.mark.parametrize(
    ("field", "pair"),
    [("0%（1/300）", (1, 300)), ("0%（0/5）", (0, 5)), ("-", (None, None))],
)
def test_window_not_lifetime(field, pair):
    text = f"""{w.START}
| Pod | 已运行 | CPU 用量(m, 窗口) | CPU 上限(m) | 被限流周期占比(窗口) | 被限流周期占比(启动以来) | 内存 | 网络 | 丢包 | 错误 |
|---|---|---|---|---|---|---|---|---|---|
| frontend-aaaaaaaa-abcde | 15 | 99 | 20 | {field} | 95% | - | - | - | - |
采集等待合计约 23 秒。各指标独立刷新，不能从回包时间倒推采样区间。"""
    raw = {"observed": 1, "projection": [{"service": "frontend"}]}
    (row,) = w.table(text, raw, {})["rows"]
    assert (row["hits"], row["periods"]) == pair
    assert row["endpoints_ms"] is None and not row["bound"]
    with pytest.raises(ValueError):
        w.table(text.replace(w.counter.HEADER, "启动以来"), raw, {})
    with pytest.raises(ValueError):
        w.table(text.replace(" | " + field + " | 95%", " | 0%（1/0） | 95%"), raw, {})
