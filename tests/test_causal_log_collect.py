"""Offline fixtures for log parsing and CLI boundary conversion."""

import json

import pytest

from experiments.business import causal_log_pod as pod
from scripts import causal_log_collect as c


def test_unprivileged_pair():
    ns, doc = pod.manifests("cfs-probe-" + "f" * 12)
    assert (
        ns["metadata"]["labels"]["pod-security.kubernetes.io/enforce"] == "restricted"
    )
    spec = doc["spec"]
    assert (
        not spec["automountServiceAccountToken"]
        and spec["activeDeadlineSeconds"] == 180
    )
    assert spec["securityContext"]["runAsNonRoot"]
    assert len(spec["containers"]) == 2
    for m in spec["containers"]:
        assert m["resources"]["limits"]["cpu"] == "100m"
        assert m["imagePullPolicy"] == "Never"
        assert "127.0.0.1" in m["command"][-2]
        assert m["name"] == m["command"][-1]


def test_precision_and_transmitted_bound():
    base = c.stamp("2026-12-01T00:00:00Z")
    assert c.stamp("2026-12-01T00:00:00.1Z") == base + 10**8
    assert c.stamp("2026-12-01T00:00:00.123456789Z") == base + 123456789
    assert c.wire_time("ignored ?sinceTime=2026-12-01T00%3A00%3A00Z&tail=-1") == base
    for value in ("", "2026-12-01T00:00:00.1234567890Z", "2026-12-01T00:00:00"):
        with pytest.raises(ValueError):
            c.stamp(value)
    with pytest.raises(ValueError):
        c.wire_time("no bound")
    with pytest.raises(ValueError):
        c.wire_time("?sinceTime=2026-12-01T00:00:00Z&sinceTime=2026-12-01T00:00:01Z")


def example(jump):
    lines = {r: [] for r in c.ROLES}
    for i in range(1200):
        delta = i - 2 if jump and i == 380 else i
        prefix = f"2026-12-01T00:00:00.{delta:09d}Z "
        event = [1 + i // 4, i % 4, c.stamp(prefix.strip()), i]
        lines[c.source(i)].append(prefix + json.dumps(event))
    for v in lines.values():
        v.append("2026-12-01T00:00:01Z done")
    return {k: "\n".join(v) for k, v in lines.items()}


@pytest.mark.parametrize("jump", [True, False])
def test_preserve_causal_order_and_actual_inclusive_filter(jump):
    full = example(jump)

    def pull(role, cut):
        return full[role], c.stamp(cut) // c.NS * c.NS

    d = c.assemble(full, pull)
    assert len(d["rows"]) == 1200
    assert d["rows"][396][2] == c.NS + 396
    assert [v["at"] for v in d["queries"]] == ([396, 379] if jump else [396])
    assert d["queries"][0]["got"] == list(range(1200))
    assert d["queries"][0]["effective_ns"] == [c.NS, c.NS]


@pytest.mark.parametrize(
    "change", ["wrong", "missing", "again", "extra", "short", "changed"]
)
def test_binding(change):
    full = example(False)
    s = full["client"].splitlines()
    if change == "wrong":
        s[0] = full["server"].splitlines()[0]
    if change == "missing":
        del s[0]
    if change == "again":
        s.insert(1, s[0])
    if change == "extra":
        s.append(s[0])
    if change == "short":
        s.pop()
    if change == "changed":
        s[0] = s[0].replace(".000000000Z", ".000000001Z")
    altered = {**full, "client": "\n".join(s)}
    with pytest.raises(ValueError):
        c.assemble(
            full if change == "changed" else altered, lambda role, _: (altered[role], 0)
        )


def test_measured_pair_and_actual_time_query():
    from pathlib import Path

    from scripts.causal_log_audit import assess

    d = json.loads(
        (Path(__file__).resolve().parents[1] / "docs" / "CAUSAL_LOG.json").read_text(
            "utf8"
        )
    )
    out = assess(d)
    assert out["order"]["wall"]["reversed"] == 2
    assert out["order"]["prefix"]["reversed"] == 6
    assert all(v["call_wall"]["negative"] == 2 for v in out["process"].values())
    fixed, chosen = out["queries"]
    assert fixed["causal"]["miss"] == 0 and fixed["causal"]["extra"] == 2
    assert chosen["causal"]["miss"] == 44 and chosen["causal"]["extra"] == 3
    for q in (fixed, chosen):
        assert q["effective_ns"] == [q["prefix_ns"] // c.NS * c.NS] * 2
        assert q["effective"]["miss"] == q["effective"]["extra"] == 0
