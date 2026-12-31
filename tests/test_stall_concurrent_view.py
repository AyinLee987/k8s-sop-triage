"""Match the R447 offline comparison against its public, same-clock observations."""

import json
from statistics import median

from scripts import stall_concurrent_view as view


def embedded():
    html = view.render()
    assert html == view.model.DOC.with_suffix(".html").read_text(encoding="utf-8")
    assert (
        "default-src 'none'" in html and "src=" not in html and "__DATA__" not in html
    )
    return json.loads(
        html.split('id="data" type="application/json">', 1)[1].split("</script>", 1)[0]
    )


def test_all_four_blocks_use_formal_rows_and_no_controller_clocks():
    source = view.model.verified()["formal"]
    data = embedded()
    assert set(data) == {"blocks", "counts"}
    assert data["counts"] == source["counts"]
    assert len(data["blocks"]) == 4
    for i, b in enumerate(data["blocks"]):
        assert set(b["groups"]) == set("HAaBbDE")
        raw = source["rows"][i * 21 : (i + 1) * 21]
        for arm, group in b["groups"].items():
            assert len(group) == 3
            expected = [r for r in raw if r["arm"] == arm]
            for obs, r in zip(group, expected, strict=True):
                assert set(obs) == {
                    "seq",
                    "client_ms",
                    "control_ms",
                    "round_ms",
                    "lag_ns",
                    "health_ns",
                    "serving",
                }
                assert obs == {k: r[k] for k in obs}
            assert b["medians"][arm] == median(
                r["client_ms"] - r["control_ms"] for r in expected
            )
        assert b["delta"] == {
            a + c: b["medians"][a] - b["medians"][c]
            for a, c in ("Db", "DA", "Ea", "EB")
        }


def test_default_contrast_and_reverse_keep_response_separate_from_duration():
    groups = embedded()["blocks"][0]["groups"]
    assert [groups[k][0]["seq"] for k in "DbA"] == [1, 7, 13]
    assert [groups[k][0]["seq"] for k in "EaB"] == [4, 10, 19]
    for k in "DbAEaB":
        r = groups[k][0]
        assert r["serving"]
        assert (r["health_ns"] >= 100_000_000) == (k in "DAEa")
        assert (r["round_ms"] >= 100) == (k in "DbEB")
        residual = r["client_ms"] - r["control_ms"] - r["round_ms"]
        assert (residual >= 100) == (k in "AEa")
    d = groups["D"][0]
    assert d["health_ns"] + d["lag_ns"] < d["round_ms"] * 1_000_000
    assert d["client_ms"] - d["control_ms"] - d["round_ms"] < 6
