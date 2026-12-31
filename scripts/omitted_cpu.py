"""R432. Verify release and measurement availability before looking up CPU labels."""

from datetime import datetime, timedelta

from scripts import dispatch_line_run as reads
from scripts import pod_window as counters

r, p, h, need = counters.release, counters.p, counters.h, counters.need
DOC = r.DOC.with_name("OMITTED_CPU.json")
DIGEST = "d8a2bb3edc6f0b52870f3e3dd024df099fc770b6022f3d7328add479e118ad73"


def launched(pod, raw):
    status = pod["status"]["containerStatuses"]
    times = {}
    for x in status:
        name = x["name"]
        need(name not in times)
        for side in ("start", "end"):
            pair = [
                v
                for v in raw[side]["data"]["rows"]
                if v["service"] == pod["metadata"]["labels"]["app"]
                and v["container"] == name
            ]
            need(len(pair) == 1)
            need(
                pair[0]["cid"] == p.s.audit.audit.log.checksum(x["containerID"])
                and pair[0]["restarts"] == x["restartCount"]
            )
        running = x["state"].get("running", {})
        if not running.get("startedAt"):
            return None
        times[name] = datetime.fromisoformat(running["startedAt"]).timestamp()
    need(times and set(times) == {v["name"] for v in pod["spec"]["containers"]})
    return times.get("server", max(times.values()))


def window(row, start_ms, first_ms):
    if not row or row["periods"] is None:
        return "unmeasured"
    need(row["bound"] and 0 <= row["hits"] <= row["periods"] and row["periods"] > 0)
    if start_ms is None:
        return "no_start"
    endpoints = row["endpoints_ms"]
    if type(endpoints) is not list:
        return "no_common_end"
    left, right = endpoints
    need(left < right)
    if left - 1 <= start_ms:
        return "before_start"
    if right + 1 > first_ms:
        return "late"
    return "verified"


def candidate(omitted, release, row, window_status):
    known = release["state"] in ("lower", "not_lower")
    d = release["drop"] if known else None
    limit = release.get("server")
    cap = (
        limit <= 30
        if release["active"] and limit is not None and limit == release.get("pod")
        else None
    )
    positive = None if not row or row["hits"] is None else row["hits"] > 0
    t = positive if window_status == "verified" else None
    return {
        "omitted": omitted,
        "D": d,
        "T": t,
        "M": d is True and t is True,
        "W": d is True and positive is True,
        "cap": cap,
        "revision": release["state"],
        "window": window_status,
        "hits": row["hits"] if row else None,
        "periods": row["periods"] if row else None,
    }


def issue(scene, seat, expected):
    since, until = [(scene / n).read_text().strip() for n in ("since", "until")]
    begin = (datetime.fromisoformat(until) - timedelta(seconds=1000)).strftime(
        "%Y-%m-%dT%H:%M:%SZ"
    )
    text = (scene / "ticket.txt").read_text(encoding="utf8")
    ticket = (
        text
        + f"\n工单用户采样的起点 {since}，跨度见工单。可查询的日志时段 {begin} 至 {until}，UTC。"
    )
    need(
        p.s.audit.audit.log.checksum(ticket)
        == expected["issued"]
        == (seat / "ticket.sha").read_text()
    )
    return ticket


def collect_case(folder, row, source, metrics, early, answers):
    seat = folder / "seats" / row["seats"]["A"]
    scene = folder / row["slot"]
    need(
        h.get(seat / "scope.json") == {"cfg": "config", "slot": row["slot"], "arm": "A"}
    )
    ticket = issue(scene, seat, metrics)
    raw = h.get(scene / "measure.json")
    current = r.raw_prefix(seat, {"ticket": ticket}, early)
    need(current == source)
    read = p.s.audit.audit.prior.r.read_numbered
    obs = read(seat / "observed")
    wires = read(seat / "transport")
    deps = {tool: v["request"] for tool, v in source["requests"].items()}
    n = max(deps.values())
    need(n <= early["kept"] and set(deps) >= {"pods", "replicasets"})
    pods = [r.parse_object(line) for line in obs[deps["pods"] - 1]["data"].splitlines()]
    inventory = {name: v for (_, name), v in r.unique(pods).items()}
    table = counters.table(ticket, raw, inventory)
    need(table["rows"] == metrics["rows"])
    records = {x["service"]: x for x in table["rows"]}
    seen = {pod["metadata"]["labels"]["app"]: pod for pod in pods}
    need(len(records) == len(seen) == len(pods) and records.keys() == seen.keys())
    ref = raw["observed"]
    opened = float((seat / "opened").read_text())
    launched_cli = h.get(seat / "cli.json")["started"]
    first = wires[0]["began"] / 1e9
    ready = wires[n - 1]["encoded"] / 1e9
    need(ref <= opened <= launched_cli <= first <= ready)
    need(all(reader is not None for pair in answers.values() for reader in pair))
    mentioned = set().union(
        *(set(reader) for pair in answers.values() for reader in pair)
    )
    options = {}
    for name, release in source["services"].items():
        record = records.get(name)
        pod = seen.get(name)
        started = launched(pod, raw) if pod else None
        offset = None if started is None else (started - ref) * 1000
        status = window(record, offset, (first - ref) * 1000)
        item = candidate(name not in mentioned, release, record, status)
        item.update(
            start_ms=None if offset is None else round(offset, 3),
            containers=len(pod["spec"]["containers"]) if pod else 0,
        )
        options[name] = item
    timing = {
        "requests": deps,
        "ready_request": n,
        "opened_ms": round((opened - ref) * 1000),
        "worker_ms": round((launched_cli - ref) * 1000),
        "first_ms": round((first - ref) * 1000),
        "encoded_ms": round((ready - ref) * 1000),
        "since_open_ms": round((ready - opened) * 1000),
    }
    return options, timing


def collect(root):
    source, metrics, early = r.verified(), counters.verified(), p.verified()
    answers = reads.choices(reads.verified())
    need(source.keys() == metrics.keys() == early.keys() == answers.keys())
    cases = {}
    when = {}
    for local, audit in (("isolated287", p.s.base.audit), (p.s.FRESH, p.s.audit)):
        folder = root / local
        for row in audit.receipt(folder):
            k = row["case"]
            need(k not in cases)
            cases[k], when[k] = collect_case(
                folder, row, source[k], metrics[k], early[k], answers[k]["L"]
            )
    need(cases.keys() == source.keys())
    return {
        "sources": [r.DIGEST, counters.DIGEST, reads.DIGEST],
        "cases": dict(sorted(cases.items())),
        "when": dict(sorted(when.items())),
    }


def verified():
    data = h.get(DOC)
    need(
        h.digest(data) == DIGEST
        and data["sources"] == [r.DIGEST, counters.DIGEST, reads.DIGEST]
    )
    need(data["cases"].keys() == data["when"].keys() == r.verified().keys())
    return data
