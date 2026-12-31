"""R392. Transfer the unchanged RE3 detector to all 90 RE2-OB trace files."""

import json
import time
from random import Random

from scripts import first_alert as a
from scripts import queue_extract as q

h, need = a.h, a.need
DOC = a.DOC.with_name("ALERT_TRANSFER.json")
DIGEST = "4e982638e46a02c7bc15c03cea662de75ee391ce8cf8b3b17a057e4fdd21163f"
COLUMNS = [
    "startTime",
    "duration",
    "statusCode",
    "traceID",
    "serviceName",
    "operationName",
]


class Reader(a.traces.Reader):
    def __init__(self):
        self.deadline = time.monotonic() + 1800
        self.remaining = 1500 * 2**20
        self.files = q.inventory(
            json.loads(
                self.get(
                    f"api/datasets/phamquiluan/RCAEval/revision/{q.REV}?blobs=true",
                    8 * 2**20,
                )
            )
        )
        need(q.REV == a.traces.REV)


def index(reader, fields):
    rows = a.read(reader, "cases.parquet", ["case", "dataset", *fields]).to_pylist()
    selected = sorted(
        (r for r in rows if r["dataset"] == "RE2-OB"), key=lambda v: v["case"]
    )
    need(len(selected) == q.N)
    Random(q.SEED).shuffle(selected)
    return {f"q{i:03d}": v for i, v in enumerate(selected, 1)}


def traffic(data, cut, names):
    """Use the same completed spans regardless of status or presence of a code."""
    import pyarrow.compute as pc

    if cut is None:
        return a.ballot([], 2)
    end = pc.add_checked(data["startTime"], data["duration"])
    mask = pc.and_(pc.greater_equal(end, (cut - 60) * 10**6), pc.less(end, cut * 10**6))
    packet = data.select(["traceID", "operationName"]).filter(mask)
    rows = (
        (0, tid, a.rpc.mapping(op, names))
        for tid, op in zip(*(c.to_pylist() for c in packet.columns), strict=True)
        if tid is not None and str(tid).strip()
    )
    return a.ballot(rows, 2)


def replay(progress=None):
    names = a.logs.candidates()
    reader = Reader()
    batch = {}
    clock = {}
    for k, meta in index(reader, ["n_traces"]).items():
        tr = a.read(reader, meta["case"] + "/traces.parquet", COLUMNS)
        need(tr.num_rows == meta["n_traces"])
        end, info = a.trace_packet(tr, names)
        batch[k] = {"trigger": {**info, "traffic": traffic(tr, end, names)}}
        clock[k] = end
        del tr
        if progress:
            progress(k)
    return {
        "source": [a.DIGEST, q.MANIFEST],
        "cases": batch,
        "clock": h.digest(clock),
    }, clock


def verified():
    data = h.get(DOC)
    need(h.digest(data) == DIGEST and data["source"] == [a.DIGEST, q.MANIFEST])
    need(data["cases"].keys() == {f"q{i:03d}" for i in range(1, q.N + 1)})
    for item in data["cases"].values():
        row = item["trigger"]
        need(
            0
            <= row["spans"]
            <= row["errors"] - row["no_id"]
            <= row["n"] - row["missing"]
        )
        ages = row["first_errors"]
        need(not ages or (len(ages) >= 3 and ages[-1] == -1 and ages[0] >= -60))
        for name in ["emitter", "rpc", "traffic"]:
            vote = row[name]
            need(vote["pick"] == a.rpc.peak([(n, s) for s, n in vote["votes"].items()]))
            need(ages or not (vote["unknown"] or vote["votes"]))
    return data


if __name__ == "__main__":
    need(replay(print)[0] == verified())
