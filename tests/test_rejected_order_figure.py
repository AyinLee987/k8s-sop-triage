import csv
import xml.etree.ElementTree as et

import pytest

from scripts import rejected_order_figure as fig


def test_one_nested_bar_per_measured_order():
    path = fig.run.DATA
    with path.open(encoding="utf8", newline="") as f:
        data = list(csv.DictReader(f))
    image = fig.render(data)
    assert image + "\n" == path.with_suffix(".svg").read_text(encoding="utf8")
    bars = et.fromstring(image).findall("{*}g")
    assert len(bars) == 36
    for g, row in zip(
        bars,
        sorted(data, key=lambda r: [x[0] for x in fig.ROWS].index(r["case"])),
        strict=True,
    ):
        before, during, after = g.findall("{*}rect")
        a, b, c = (float(p.get("width")) for p in (before, during, after))
        assert [a, b, a + b + c] == pytest.approx(
            [int(row[k]) / 1e6 * 1.16 for k in ("start", "duration", "total")],
            abs=0.002,
        )
        assert float(during.get("x")) == pytest.approx(235 + a, abs=0.002)
        assert float(after.get("x")) == pytest.approx(235 + a + b, abs=0.002)
