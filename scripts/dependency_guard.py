"""R397. Rebuild dependency signals before joining old choices or incident labels."""

from scripts import alert_transfer as transfer
from scripts import dependency_windows as graph

base = graph.base
h, need = base.h, base.need
DOC = base.DOC.with_name("DEPENDENCY_GUARD.json")
DIGEST = "fb8755590773bfd877bf184e04726201226ca0bb85a7a964dab9e0672af8aa9d"


def replay(progress=None, check=None):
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
                reader,
                meta[key]["case"] + "/traces.parquet",
                [*transfer.COLUMNS, "spanID", "parentSpanID"],
            )
            need(data.num_rows == meta[key]["n_traces"])
            cut, observed = base.trace_packet(data, names)
            need(cut is not None and all(ref[k] == v for k, v in observed.items()))
            times[key] = cut
            result[key] = graph.extract(data, names, cut, ref)
            if check:
                check(data, names, cut, ref, result[key])
            del data
            if progress:
                progress(key)
        need(h.digest(times) == raw["clock"])
    need(len(result) == 50)
    return {"sources": [base.DIGEST, transfer.DIGEST], "events": result}


def verified():
    data = h.get(DOC)
    need(h.digest(data) == DIGEST and data["sources"] == [base.DIGEST, transfer.DIGEST])
    cases = {**base.verified()["cases"], **transfer.verified()["cases"]}
    need(
        data["events"].keys()
        == {k for k, v in cases.items() if v["trigger"]["first_errors"]}
    )
    for key, item in data["events"].items():
        vote = cases[key]["trigger"]["rpc"]
        need(item["pick"] == vote["pick"])
        history = item["history"]
        need(history["full"] == (history["coverage_us"] == 300 * graph.SECOND))
        for info in (history, item["alarm"]):
            for direction, n in info["pairs"].items():
                a, b = direction.split(">")
                need(
                    a != b
                    and 0
                    < n
                    <= min(info["seen"][a], info["seen"][b], info["proxy"][direction])
                )
            for side, subset in (("linked", "pairs"), ("earlier", "linked")):
                for edge, n in info[side].items():
                    need(
                        edge.split(">")[0] == item["pick"]
                        and 0 < n <= min(info[subset][edge], info["voter_ids"])
                    )
    return data["events"]


if __name__ == "__main__":
    from scripts import dependency_verify

    verified()
    need(replay(progress=print, check=dependency_verify.check) == h.get(DOC))
