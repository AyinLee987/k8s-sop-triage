"""R392. Independently replay the sealed RE2-OB alerts without reading labels."""

from random import Random

from scripts import alert_transfer as frozen
from scripts import first_alert_check as audit
from scripts.path_summary import operation

h, need, q = audit.h, audit.need, frozen.q


def _traffic(spans, cut, names):
    pairs = set()
    if cut is not None:
        start, end = (cut - 60) * 1_000_000, cut * 1_000_000
        for finish, trace, raw in spans:
            if start <= finish < end and trace is not None and str(trace).strip():
                method = operation(raw)
                service = (
                    method.split("/")[0].split(".")[-1].lower() if method else None
                )
                pairs.add((trace, service if service in names else None))
    return audit._votes(pairs)


def _case(rows, names):
    # Keep just the fields needed for the all-status ballot until the cutoff is known.
    spans = []

    def observe():
        for row in rows:
            _, trace, start, duration, _, method = row
            if start is not None and duration is not None:
                spans.append((start + duration, trace, method))
            yield row

    cut, packet = audit.inspect_traces(observe(), names)
    packet["traffic"] = _traffic(spans, cut, names)
    return cut, packet


def check(progress=None):
    expected = h.get(frozen.DOC)
    need(h.digest(expected) == frozen.DIGEST)
    need(expected["source"] == [audit.DIGEST, q.MANIFEST])
    reader = frozen.Reader()
    names = audit.logs.candidates()
    cases = sorted(
        (key, n)
        for key, dataset, n in audit._rows(
            reader, "cases.parquet", ("case", "dataset", "n_traces")
        )
        if dataset == "RE2-OB"
    )
    need(len(cases) == len({key for key, _ in cases}) == q.N == 90)
    Random(q.SEED).shuffle(cases)
    clock = {}
    picks = dict.fromkeys(("emitter", "rpc", "traffic"), 0)
    total = 0
    for i, (key, count) in enumerate(cases, 1):
        case = f"q{i:03d}"
        rows = audit._rows(reader, key + "/traces.parquet", audit.TRACES)
        cut, packet = _case(rows, names)
        need(packet["n"] == count)
        if expected["cases"][case] != {"trigger": packet}:
            raise ValueError(f"R392 replay differs for {case}")
        clock[case] = cut
        total += count
        for method in picks:
            picks[method] += packet[method]["pick"] is not None
        if progress:
            progress(case)
    need(
        clock.keys() == expected["cases"].keys()
        and h.digest(clock) == expected["clock"]
    )
    return {
        "cases": len(clock),
        "spans": total,
        "alerts": sum(v is not None for v in clock.values()),
        "picks": picks,
        "clock": h.digest(clock),
        "digest": h.digest(expected),
    }


if __name__ == "__main__":
    print(h.encode(check()))
