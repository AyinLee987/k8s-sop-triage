"""R393. Reuse the exact first alarm clock to check interface and startup agreement."""

from scripts import alert_transfer as t
from scripts import veto_logs as logs

a, h, need = t.a, t.h, t.need
DOC = t.DOC.with_name("ALERT_STARTS.json")
DIGEST = "5aca106a56654173cb60199a3dedc2ffff50995a51053367dde23ec50e5df280"


def offsets(rows, names, cut):
    norm = {s.lower(): s for s in names}
    marks = {}
    for ts, container, msg in rows:
        name = norm.get((container or "").lower())
        if (
            name
            and cut - 330 <= ts < cut + 30
            and msg
            and a.z.kind(a.z.shift.normalize(msg)) == 1
        ):
            marks.setdefault(name, []).append(ts - cut)
    return {s: sorted(v) for s, v in sorted(marks.items())}


def project(data, names, cut):
    windows = a.log_packet(data, names, cut)
    marks = offsets(
        zip(*(c.to_pylist() for c in data.columns), strict=True), names, cut
    )
    for side, offset in a.SHIFTS.items():
        window = windows[side]
        if "cells" not in window:
            continue
        for s in names:
            cells = window["cells"].get(s, [[0, 0, 0], [0, 0, 0]])
            for index, lo in enumerate([offset - 300, offset - 150]):
                need(
                    sum(lo <= delta < lo + 150 for delta in marks.get(s, []))
                    == cells[index][1]
                )
    return {"windows": windows, "marks": marks}


def collect(clock):
    d = t.verified()
    need(d["clock"] == h.digest(clock))
    reader = logs.Reader()
    meta = t.index(reader, ["n_logs"])
    names = a.logs.candidates()
    rows = {}
    for k, r in d["cases"].items():
        end = clock[k]
        need((end is not None) == bool(r["trigger"]["first_errors"]))
        if end is None:
            continue
        data = a.read(
            reader,
            meta[k]["case"] + "/logs.parquet",
            ["timestamp", "container_name", "message"],
        )
        need(data.num_rows == meta[k]["n_logs"])
        rows[k] = project(data, names, end)
    return {"sources": [t.DIGEST, logs.MANIFEST], "rows": rows}


def verified():
    data = h.get(DOC)
    need(h.digest(data) == DIGEST and data["sources"] == [t.DIGEST, logs.MANIFEST])
    packets = t.verified()["cases"]
    need(
        data["rows"].keys()
        == {k for k, v in packets.items() if v["trigger"]["first_errors"]}
    )
    return data["rows"]


if __name__ == "__main__":
    import sys
    from pathlib import Path

    need(collect(h.get(Path(sys.argv[1]))) == h.get(DOC))
    print(len(verified()))
