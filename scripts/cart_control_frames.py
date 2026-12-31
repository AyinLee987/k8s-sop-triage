"""R425. Verify the response-less intervals against HTTP/2 frame headers only."""

import json
from collections import Counter
from pathlib import Path

from scripts import cart_frame_result as trial

h, need = trial.h, trial.require
DOC = Path(__file__).resolve().parents[1] / "docs" / "CART_CONTROL_FRAMES.json"
DIGEST = "52a696fab4c5b4f02bf229e018d481f0b07f82c9a83a29c8330d6472f828b89d"


def headers(chunks):
    data = b"".join(chunks)
    result = []
    while data:
        need(len(data) >= 9)
        size = int.from_bytes(data[:3], "big")
        need(len(data) >= 9 + size)
        # Only protocol constants, not opaque payloads or channel identifiers.
        result.append(
            [data[3], data[4], int.from_bytes(data[5:9], "big") & 0x7FFFFFFF, size]
        )
        data = data[size + 9 :]
    return result


def subset(d):
    return [
        r for r, f in zip(d["rows"], d["frames"], strict=True) if f["data_ms"] is None
    ]


def project(folder):
    d = trial.verified()
    need(trial.archive(folder) == d)
    timing = json.loads((folder / "local-timing.json").read_bytes())
    starts = [v[1] for v in timing["stamps"] if v[3] > 0]
    out = []
    for row in subset(d):
        i = row["seq"] - 1
        start = starts[i]
        stop = starts[i + 1] if i + 1 < len(starts) else 2**63
        chunks = [
            bytes.fromhex(data)
            for _, direction, data, received, _ in timing["outer"]
            if direction == "reply" and start <= received < stop
        ]
        out.append({"seq": i + 1, "headers": headers(chunks)})
    return {"data": trial.DIGEST, "observations": out}


def tally(d, proof):
    need(proof["data"] == trial.DIGEST)
    totals = Counter()
    for row, obs in zip(subset(d), proof["observations"], strict=True):
        need(row["seq"] == obs["seq"])
        frame_list = obs["headers"]
        need(bool(frame_list) == (row["outer_ms"] is not None))
        if frame_list == [[6, 1, 0, 8]]:
            totals["ping_ack_only"] += 1
        elif frame_list:
            totals["other"] += 1
        else:
            totals["empty"] += 1
    return dict(totals)


def verified():
    proof = h.get(DOC)
    need(h.digest(proof) == DIGEST)
    return tally(trial.verified(), proof)


if __name__ == "__main__":
    print(verified())
