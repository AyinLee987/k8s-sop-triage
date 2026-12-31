"""R423. Read the pinned ZIP directory and selected small label members only."""

import hashlib
import io
import json
import re
import struct
import zipfile
import zlib
from collections import Counter, defaultdict
from pathlib import Path
from urllib.request import Request, urlopen

from scripts import harness_session as h

DOC = Path(__file__).resolve().parents[1] / "docs" / "ARENA_INVENTORY.json"
DIGEST = "1650806c30797799c0f17188f6645ab524a68156d62fc3fa3f80bb32f8770573"

REV = "7c73e77d5a5109d30461417757c1c6ba3c234534"
FILES = [
    [
        "single/case1/Case-1.zip",
        "d2cfb8bfdf0820524ef1317bcc74febeb1dd1293109348d23a5f05c9e4cf7e2b",
        126544106,
    ],
    [
        "single/case2/Case-2.zip",
        "35aaa2f29aad91bda2c47adbc7f415ebdd0a868ac236bbde67c49d12d671bf05",
        81284534,
    ],
    [
        "complex/case1/Case-1.zip",
        "06dd207b41289e59f311db6ebc1cab4372cfe78371d0d82f84f62ebf7ebe9e23",
        451809723,
    ],
    [
        "complex/case2/Case-2.zip",
        "e0f8d87e4bd9e23457d2e22b0f97315a00e229f1055ed2d62279bbd9528aaed4",
        158850004,
    ],
]
MEDIA = f"https://media.githubusercontent.com/media/AIOpsArena/dataset/{REV}/"
RAW = f"https://raw.githubusercontent.com/AIOpsArena/dataset/{REV}/"
MAXIMUM = 64 * 2**20


def need(ok):
    if not ok:
        raise ValueError("invalid Arena metadata")


class Ranges:
    def __init__(self, key, sha, n):
        self.key = key
        self.n = n
        self.sha = sha
        self.remaining = 15 * 2**20

    def pointer(self):
        self.remaining -= 256
        with urlopen(RAW + self.key, timeout=30) as r:
            need(
                r.status == 200
                and r.read(256).decode().splitlines()
                == [
                    "version https://git-lfs.github.com/spec/v1",
                    f"oid sha256:{self.sha}",
                    f"size {self.n}",
                ]
            )

    def read(self, offset, length):
        need(0 <= offset < offset + length <= self.n and length <= self.remaining)
        self.remaining -= length
        last = offset + length - 1
        req = Request(
            MEDIA + self.key,
            headers={"Range": f"bytes={offset}-{last}", "Accept-Encoding": "identity"},
        )
        with urlopen(req, timeout=110) as r:
            need(
                r.status == 206
                and r.getheader("Content-Range") == f"bytes {offset}-{last}/{self.n}"
            )
            need(r.getheader("Content-Encoding") in (None, "identity"))
            data = r.read(length + 1)
            need(len(data) == length)
            return data


def directory(reader):
    reader.pointer()
    size = min(reader.n, 65536)
    tail = reader.read(reader.n - size, size)
    magic, disk, start, here, total, length, offset, comment = struct.unpack(
        "<4s4H2IH", tail[-22:]
    )
    need(
        magic == b"PK\x05\x06"
        and disk == start == comment == 0
        and here == total
        and 0 < total < 5000
    )
    need(0 < length < 2 * 2**20 and offset + length + 22 == reader.n)
    buf = (
        tail[-length - 22 :]
        if size >= length + 22
        else reader.read(offset, length + 22)
    )
    with zipfile.ZipFile(io.BytesIO(buf)) as z:
        infos = z.infolist()
        need(len(infos) == total and len({i.filename for i in infos}) == total)
        entries = [
            {
                "path": v.filename,
                "local": offset + v.header_offset,
                "compressed": v.compress_size,
                "size": v.file_size,
                "method": v.compress_type,
                "crc": v.CRC,
            }
            for v in infos
        ]
    need(all(0 <= f["local"] < offset for f in entries))
    return {
        "offset": offset,
        "hash": hashlib.sha256(buf).hexdigest(),
        "entries": entries,
    }


def member(reader, index):
    entries = index["entries"]
    labels = [
        v
        for v in entries
        if re.fullmatch(r"Case-[12]/groundtruth/groundtruth\.json", v["path"])
    ]
    need(len(labels) == 1)
    item = labels[0]
    start = item["local"]
    stop = min([r["local"] for r in entries if r["local"] > start] + [index["offset"]])
    need(0 < stop - start <= 2**20 and 0 < item["size"] <= 2**20)
    raw = reader.read(start, stop - start)
    tag, _, flags, method, _, _, _, _, _, name, extra = struct.unpack(
        "<4s5H3I2H", raw[:30]
    )
    need(tag == b"PK\x03\x04" and not flags & 1 and method == item["method"])
    need(raw[30 : 30 + name] == item["path"].encode("ascii"))
    left = 30 + name + extra
    payload = raw[left : left + item["compressed"]]
    need(len(payload) == item["compressed"])
    if method == 8:
        decoder = zlib.decompressobj(-15)
        data = decoder.decompress(payload, item["size"] + 1)
        need(decoder.eof and not decoder.unused_data and not decoder.unconsumed_tail)
    else:
        need(method == 0)
        data = payload
    need(len(data) == item["size"] and zlib.crc32(data) == item["crc"])
    return {
        "sha": hashlib.sha256(data).hexdigest(),
        "ground": json.loads(data),
        "bytes": len(raw),
    }


COLUMNS = ("timestamp", "service", "cmdb_id", "failure_type", "duration")
CART = r"(?:cartservice|cart-service)"
CACHE = r"(?:redis-cart|cart-redis|redis)"


def side(v):
    for pattern, name in ((CART, "cart"), (CACHE, "redis")):
        if re.fullmatch(r"(?:[\w-]+\.)?" + pattern + r"(?:-\d+)?", v.lower()):
            return name
    return None


def summarize(reader, index, payload):
    ground = payload["ground"]
    need(set(ground) == set(COLUMNS))
    groups = defaultdict(set)
    n = 0
    unknown = 0
    for start, service, instance, fault, duration in zip(
        *(ground[k] for k in COLUMNS), strict=True
    ):
        n += 1
        if not (
            type(start) is int
            and type(duration) is int
            and duration > 0
            and all(
                isinstance(v, str) and v.strip() for v in (service, instance, fault)
            )
        ):
            unknown += 1
            continue
        site = side(service)
        if site != side(instance):
            unknown += 1
            continue
        category = re.sub(r"[ _-]+", "-", fault.lower().strip())
        need(re.fullmatch("[a-z0-9-]+", category))
        tag = site or "other-" + h.digest(service)[:12]
        groups[tag, category, start, start + duration].add(instance)
    episodes = []
    for key, values in sorted(groups.items()):
        tag, category, left, right = key
        overlap = any(
            a < right and b > left for k in groups if k != key for a, b in [k[2:]]
        )
        episodes.append(
            {
                "id": h.digest(key),
                "target": tag.split("-")[0],
                "fault": category,
                "instances": len(values),
                "overlap": overlap,
            }
        )
    entries = index["entries"]
    metrics = sum(
        "/metric/" in e["path"] and e["path"].endswith(".csv") and e["size"] > 0
        for e in entries
    )
    traces = sum(
        "/trace/" in e["path"] and e["path"].endswith(".csv") and e["size"] > 0
        for e in entries
    )
    return {
        "archive": reader.key,
        "size": reader.n,
        "directory": index["hash"],
        "members": len(entries),
        "manifest": payload["sha"],
        "label_bytes": payload["bytes"],
        "rows": n,
        "unknown": unknown,
        "metrics": metrics,
        "traces": traces,
        "episodes": episodes,
    }


def decide(packs):
    seen = Counter()
    candidates = []
    for p in packs:
        episodes = p["episodes"]
        seen.update(e["id"] for e in episodes)
        if p["unknown"] or not p["metrics"] or not p["traces"]:
            continue
        tally = Counter((e["target"], e["fault"]) for e in episodes if not e["overlap"])
        for fault in sorted({e["fault"] for e in episodes}):
            if min(tally[a, fault] for a in ("cart", "redis")) >= 2:
                candidates.append([p["archive"], fault])
    return {
        "events": len(seen),
        "duplicates": sorted(k for k, v in seen.items() if v > 1),
        "candidates": candidates,
        "advance": bool(candidates),
    }


def collect(local=None):
    need(len(FILES) * 15 * 2**20 <= MAXIMUM)
    packs = []
    for i, row in enumerate(FILES):
        reader = Ranges(*row)
        if local is None:
            index = directory(reader)
            report = member(reader, index)
        else:
            index = h.get(local / f"directory{i}.json")
            report = h.get(local / f"labels{i}.json")
        packs.append(summarize(reader, index, report))
    return {"revision": REV, "packages": packs, "result": decide(packs)}


def verified():
    d = h.get(DOC)
    need(h.digest(d) == DIGEST and d["revision"] == REV)
    need(d["result"] == decide(d["packages"]))
    need(
        [(v["archive"], v["size"]) for v in d["packages"]]
        == [(key, n) for key, _, n in FILES]
    )
    return d


if __name__ == "__main__":
    d = verified()
    for pack in d["packages"]:
        print(
            pack["archive"],
            pack["rows"],
            pack["unknown"],
            len(pack["episodes"]),
            [
                (e["target"], e["fault"], e["overlap"])
                for e in pack["episodes"]
                if e["target"] != "other"
            ],
        )
    print(d["result"]["events"], len(d["result"]["duplicates"]), d["result"]["advance"])
