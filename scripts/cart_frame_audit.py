"""R425. Match the test client's empty-basket requests to relay observations."""

import json
from collections import Counter

from scripts import cart_deadline_join as deadlines

NULLS = b"*3\r\n" + 3 * b"$-1\r\n"


def require(ok):
    if not ok:
        raise ValueError("incomplete GetCart frame evidence")


def read_cache(parts, key, start, stop):
    # Only one such synthetic key ever appears. Keep PING, INFO and ECHO out.
    request = (
        b"*5\r\n$5\r\nHMGET\r\n$33\r\n"
        + key.encode("ascii")
        + b"\r\n$6\r\nabsexp\r\n$6\r\nsldexp\r\n$4\r\ndata\r\n"
    )
    chunks = {}
    for link, phase, raw, received, handed in parts:
        if start <= received < stop:
            require(phase in {"request", "reply"} and received <= handed < stop)
            chunks.setdefault((link, phase), []).append(
                (bytes.fromhex(raw), received, handed)
            )

    def locate(phase, pattern):
        matches = []
        for (link, direction), pieces in chunks.items():
            if direction != phase:
                continue
            buf = b"".join(p[0] for p in pieces)
            if pattern not in buf:
                continue
            require(buf.count(pattern) == 1)
            last = buf.index(pattern) + len(pattern)
            for data, received, handed in pieces:
                last -= len(data)
                if last <= 0:
                    matches.append((link, received, handed))
                    break
        require(len(matches) == 1)
        return matches[0]

    link, _, sent = locate("request", request)
    response, received, handed = locate("reply", NULLS)
    require(link == response and sent <= received)
    return {
        "cache_received_ms": round((received - start) / 1e6, 4),
        "cache_handed_ms": round((handed - start) / 1e6, 4),
        "cache_held_ms": round((handed - received) / 1e6, 4),
    }


def collect(folder):
    from scripts.cart_frame_stream import observe

    samples = [
        json.loads(line) for line in (folder / "client.jsonl").read_bytes().splitlines()
    ]
    server = (folder / "server.jsonl").read_text(encoding="utf8")
    redis = (folder / "redis.json").read_bytes()
    rows = deadlines.join(samples, server, redis)
    data = json.loads((folder / "local-timing.json").read_bytes())
    stamps = data["stamps"]
    warm = len(stamps) - len(samples)
    require(1 <= warm <= 5 and all(seq == 0 for _, _, _, seq in stamps[:warm]))
    require([s[3] for s in stamps[warm:]] == list(range(1, len(samples) + 1)))
    require([s[0] for s in stamps[warm:]] == [s["trace"] for s in samples])
    calls = [("d" + trace, tick) for trace, tick, _, _ in stamps]
    keys = [k for k, _ in calls]
    require(len(set(keys)) == len(keys))
    stored, events = deadlines.events(server)
    reads = [
        x[3][1]
        for x in reversed(json.loads(redis.decode("latin1")))
        if x[3][0].upper() == "HMGET"
    ]
    require(stored == Counter(keys) and keys == reads == ["d" + t for t in events])
    require(all([r[0] for r in pair] == [1, 2] for pair in events.values()))
    frames = observe(data["outer"], calls)
    require(len(frames) == len(stamps))
    out = []
    for i, row in enumerate(rows):
        j = warm + i
        key, start = calls[j]
        stop = calls[j + 1][1] if j + 1 < len(calls) else 2**63
        require((stop - start) / 1e6 - row["client_ms"] >= 500)
        inner = read_cache(data["inner"], key, start, stop)
        out.append({**frames[j], **inner, "drift_ns": stamps[j][2]})
    return rows, out
