"""R423. Range reads, CRC validation, comparable pairs and concurrent injections."""

import io
import zipfile
from types import SimpleNamespace

import pytest

from scripts import arena_inventory as q


class Local:
    def __init__(self):
        out = io.BytesIO()
        with zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED) as z:
            z.writestr("Case-1/log/log.csv", "not labels")
            z.writestr("Case-1/groundtruth/groundtruth.json", '{"label":1}')
            z.writestr("Case-1/unused.csv", "unused")
        self.raw = out.getvalue()
        self.n = len(self.raw)

    def pointer(self):
        pass

    def read(self, offset, length):
        return self.raw[offset : offset + length]


def test_member_only_with_crc_and_exact_name():
    reader = Local()
    index = q.directory(reader)
    assert q.member(reader, index)["ground"] == {"label": 1}
    row = index["entries"][1]
    row["crc"] += 1
    with pytest.raises(ValueError):
        q.member(reader, index)
    row["path"] = "Case-1/groundtruth/._groundtruth.json"
    with pytest.raises(ValueError):
        q.member(reader, index)


def sample(events):
    ground = {c: [] for c in q.COLUMNS}
    for s, t in events:
        for c, v in zip(q.COLUMNS, [s, t, t + "-0", "Pod_failure", 10], strict=True):
            ground[c].append(v)
    return q.summarize(
        SimpleNamespace(key="one", n=10),
        {
            "entries": [
                {"path": "/metric/a.csv", "size": 5},
                {"path": "/trace/a.csv", "size": 5},
            ],
            "hash": "hash",
        },
        {"sha": "sha", "bytes": 1, "ground": ground},
    )


def test_no_cross_pack_pooling_and_touching_allowed():
    pairs = [
        (1, "cart-service"),
        (11, "redis-cart"),
        (21, "cartservice"),
        (31, "redis"),
    ]
    assert q.decide([sample(pairs)])["advance"]
    assert not q.decide([sample(pairs[:2]), sample(pairs[2:])])["advance"]
    assert not q.decide([sample(pairs + [(30, "frontend")])])["advance"]
    assert not q.decide([sample(pairs[:2] * 2)])["advance"]
    assert q.side("redis-exporter-0") is None


def test_missing_start_is_unknown():
    record = sample([(None, "redis")])
    assert record["unknown"] == 1 and record["episodes"] == []


def test_pinned_roster():
    d = q.verified()
    assert d["result"]["events"] == 20
    assert not d["result"]["advance"] and len(d["result"]["duplicates"]) == 5
    assert [v["rows"] for v in d["packages"]] == [3, 2, 12, 23]
