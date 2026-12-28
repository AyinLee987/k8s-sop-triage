import json
from statistics import median
from xml.etree import ElementTree as ET

import pytest

from scripts import quota_figure as plot


def archive():
    return json.loads((plot.DOCS / "QUOTA_CROSS.json").read_text(encoding="utf8"))


def test_figure_is_static_and_reproducible():
    raw = (plot.DOCS / "QUOTA_CROSS.svg").read_text(encoding="utf8")
    assert raw == plot.figure()
    assert raw == plot.render(archive()[::-1])
    root = ET.fromstring(raw)
    assert {node.tag.split("}")[-1] for node in root.iter()} == {
        "svg",
        "title",
        "desc",
        "text",
        "rect",
        "line",
    }
    assert "时段 1 下降 46.87 ms" in raw and "时段 3 上升 46.79 ms" in raw
    assert "发压助手" in raw and "采样窗口不同" in raw and "仅比较本次配置" in raw


def test_bars_and_labels_use_burst_medians_and_pooled_member_counts():
    root = ET.fromstring(plot.figure())
    bars = [node for node in root.findall("{*}rect") if node.get("height") == "16"]
    labels = [node.text for node in root.findall("{*}text")]
    assert len(bars) == 18 and "0 ms" in labels and "0%" in labels
    for r in archive():
        i = 3 * r["phase"] + ("base", "service", "side").index(r["arm"])
        latency = median(median(b["elapsed_us"]) for b in r["reader"][6:30]) / 1000
        ratios = [r["members"][k]["counts"] for k in ("reader", "server", "shipper")]
        share = 100 * sum(x for x, _ in ratios) / sum(y for _, y in ratios)
        left, right = bars[2 * i : 2 * i + 2]
        assert left.get("x") == "224" and right.get("x") == "735"
        assert left.get("fill") == right.get("fill") == plot.COLORS[r["arm"]][1]
        assert float(left.get("width")) == pytest.approx(latency * 3, abs=0.006)
        assert float(right.get("width")) == pytest.approx(share * 5.4, abs=0.006)
        assert f"{latency:.2f} ms" + (" *" if i in (2, 8) else "") in labels
        assert f"{share:.1f}%" in labels


@pytest.mark.parametrize("value,reason", [(119000, "headline"), (130000, "scales")])
def test_new_results_cannot_reuse_misleading_caption_or_axis(value, reason):
    data = archive()
    service = next(r for r in data if r["arm"] == "service")
    for batch in service["reader"]:
        batch["elapsed_us"] = [value] * 6
    with pytest.raises(ValueError, match=reason):
        plot.render(data)
