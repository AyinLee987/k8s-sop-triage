"""R395. Recover event order only inside already frozen error batches."""

from itertools import groupby

from scripts import alert_transfer as transfer
from scripts import first_alert as base

h, need = base.h, base.need
DOC = base.DOC.with_name("BURST_ORDER.json")
DIGEST = "bdbb7a672bd160ae309e3d30e4fa7081b0287d5f8b77c4e0e0d67da62b3ba7df"


def seconds(rows, field):
    def at(row):
        return row[field]

    out = []
    for stamp, group in groupby(sorted(rows, key=at), key=at):
        items = list(group)
        out.append(
            {
                "second": stamp,
                "spans": len(items),
                "support": len({r[1] for r in items}),
                **{
                    name: base.ballot(items, column)
                    for name, column in (("emitter", 2), ("rpc", 3), ("alias", 5))
                },
            }
        )
    return out


def unique(vote):
    if vote["unknown"] or len(vote["votes"]) != 1:
        return None
    return next(iter(vote["votes"]))


def choices(finish, start):
    first = finish[0]
    early = unique(first["rpc"])
    return {
        "first": early,
        "two": early if first["support"] >= 2 else None,
        "last": unique(finish[-1]["rpc"]),
        "start": unique(start[0]["rpc"]),
        "emitter": unique(first["emitter"]),
        "alias": unique(first["alias"]),
    }


def project(rows, ref):
    need(len(rows) == ref["spans"] > 0)
    need(all(-60 <= r[0] < 0 and r[4] <= r[0] for r in rows))
    need(base.ballot(rows, 2) == ref["emitter"] and base.ballot(rows, 3) == ref["rpc"])
    finish, start = seconds(rows, 0), seconds(rows, 4)
    need(finish[0]["second"] == ref["first_errors"][0] and finish[-1]["second"] == -1)
    return {
        "finish": finish,
        "start": start,
        "choices": choices(finish, start),
        "mapped": base.ballot(rows, 5),
        "aliased": sum(r[2] != r[5] for r in rows),
    }


def extract(data, names, anchor, ref):
    import pyarrow.compute as pc

    end, measured = base.trace_packet(data, names)
    need(end == anchor and all(ref[k] == v for k, v in measured.items()))
    ends = pc.add_checked(data["startTime"], data["duration"])
    within = pc.and_(
        pc.greater_equal(ends, (end - 60) * 10**6), pc.less(ends, end * 10**6)
    )
    code = data["statusCode"]
    error = pc.and_(
        pc.not_equal(code, 0), pc.or_(pc.greater(code, 399), pc.less(code, 200))
    )
    rows = []
    for v in data.filter(pc.and_(within, error)).to_pylist():
        tid = v["traceID"]
        if tid is None or not str(tid).strip():
            continue
        raw = v["serviceName"]
        emitter = raw if raw in names else None
        alias = (
            "frontend" if raw == "frontendservice" and "frontend" in names else emitter
        )
        target = base.rpc.mapping(v["operationName"], names)
        start = int(v["startTime"])
        stop = (start + int(v["duration"])) // 10**6 - end
        rows.append((stop, tid, emitter, target, start // 10**6 - end, alias))
    return project(rows, ref)


def replay(clocks=None, progress=None):
    names = base.logs.candidates()
    result = {}
    for module, reader in ((base, base.traces.Reader()), (transfer, transfer.Reader())):
        raw = module.verified()
        meta = module.index(reader, ["n_traces"])
        times = {}
        for key, item in raw["cases"].items():
            ref = item["trigger"]
            if not ref["first_errors"]:
                times[key] = None
                continue
            data = base.read(
                reader, meta[key]["case"] + "/traces.parquet", transfer.COLUMNS
            )
            need(data.num_rows == meta[key]["n_traces"])
            anchor = (
                clocks[key] if clocks is not None else base.trace_packet(data, names)[0]
            )
            result[key] = extract(data, names, anchor, ref)
            times[key] = anchor
            del data
            if progress:
                progress(key)
        need(h.digest(times) == raw["clock"])
    need(len(result) == 50)
    return {"sources": [base.DIGEST, transfer.DIGEST], "events": result}


def verified():
    data = h.get(DOC)
    need(h.digest(data) == DIGEST and data["sources"] == [base.DIGEST, transfer.DIGEST])
    for info in data["events"].values():
        need(choices(info["finish"], info["start"]) == info["choices"])
    return data["events"]


if __name__ == "__main__":
    verified()
    need(replay(progress=print) == h.get(DOC))
