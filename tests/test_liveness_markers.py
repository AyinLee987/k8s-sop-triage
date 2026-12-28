"""Record boundaries and marker ownership must survive a public replay."""

import csv

import pytest

from scripts import liveness_markers as lm


def rows():
    with lm.PAPER.open(encoding="utf8", newline="") as stream:
        return list(csv.DictReader(stream))


def test_independent_marker_binding():
    items = rows()
    pages = lm.decode(items)
    assert [not p.issues for p in pages] == [
        x["original"] == "True" for x in items[::2]
    ]
    assert len({p.cart.uid for p in pages}) == len({p.redis.uid for p in pages}) == 1
    assert [p.wall_ms for p in pages] == sorted({p.wall_ms for p in pages})
    assert [p.cart.at for p in pages] == [p.redis.at for p in pages]
    assert all(p.ordinary == p.cart.epoch == p.redis.epoch for p in pages)


@pytest.mark.parametrize(
    "key",
    [
        "epoch",
        "node",
        "wall_ms",
        "sample",
        "route",
        "issues",
        "aux_status",
        "aux",
        "original",
        "read_start",
        "count",
    ],
)
def test_cannot_splice_other_fields(key):
    data = rows()
    data[3][key] = "bogus"
    with pytest.raises(ValueError):
        lm.decode(data)


def test_cannot_disguise_original_decision():
    data = rows()
    for r in data[2:4]:
        r["original"] = str(r["original"] != "True")
    with pytest.raises(ValueError):
        lm.decode(data)


def test_incomplete_pair():
    with pytest.raises(ValueError):
        lm.decode(rows()[:-1])
