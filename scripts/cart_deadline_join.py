"""R424. Link synthetic client calls to ASP.NET scopes and Redis SLOWLOG offline."""

import calendar
import datetime
import json
import re
from collections import Counter, defaultdict

from scripts import cart_deadline_replay as replay


def nanos(timestamp):
    day, fraction = timestamp.split(".")
    if not re.fullmatch(r"\d{9}Z", fraction):
        raise ValueError("invalid Docker timestamp")
    second = calendar.timegm(
        datetime.datetime.strptime(day, "%Y-%m-%dT%H:%M:%S").timetuple()
    )
    return second * 10**9 + int(fraction[:-1])


def events(source):
    calls = Counter()
    records = defaultdict(list)
    for raw in source.splitlines():
        timestamp, _, value = raw.partition(" ")
        if value.startswith("GetCartAsync called with userId="):
            calls[value.split("=", 1)[-1]] += 1
        if not value.startswith("{"):
            continue
        event = json.loads(value)
        if event.get("Category") != "Microsoft.AspNetCore.Hosting.Diagnostics":
            continue
        state = event["State"]
        if (state.get("Path"), state.get("Method"), state.get("Protocol")) != (
            "/hipstershop.CartService/GetCart",
            "POST",
            "HTTP/2",
        ):
            raise ValueError("unexpected HTTP request")
        identity = {}
        for key in ("TraceId", "RequestId", "ConnectionId"):
            entries = [scope[key] for scope in event["Scopes"] if key in scope]
            if len(entries) != 1:
                raise ValueError("ambiguous ASP.NET identity")
            identity[key] = entries[0]
        records[identity["TraceId"]].append(
            (event["EventId"], identity, nanos(timestamp), state)
        )
    return calls, records


def join(samples, server, redis):
    calls, records = events(server)
    seen = set()
    requests = set()
    channels = set()
    reads = defaultdict(list)
    # redis-cli --json may include binary initialization ECHO values. Preserve bytes
    # one-to-one. All fields used for matching have an ASCII-only contract.
    slowlog = json.loads(redis.decode("latin1"))
    if [v[0] for v in slowlog] != list(reversed(range(len(slowlog)))):
        raise ValueError("Redis log is incomplete")
    for idx, _, elapsed, command, *_ in slowlog:
        if command[0].upper() == "HMGET":
            if command[2:] != ["absexp", "sldexp", "data"]:
                raise ValueError("unexpected cache schema")
            reads[command[1]].append((idx, elapsed))
    rows = []
    previous_read = -1
    previous_start = 0
    for sample in samples:
        trace = sample["trace"]
        if not re.fullmatch("[a-f0-9]{32}", trace) or trace in seen:
            raise ValueError("invalid or repeated trace")
        seen.add(trace)
        row = sample["row"].copy()
        row.update(server_ms=None, logged_ms=None, http=None, redis_us=None)
        start = sample["start"]
        if start - previous_start < 500_000_000:
            row["clean"] = False
        previous_start = start
        key = "d" + trace
        row["clean"] &= calls[key] == 1
        read = reads[key]
        if len(read) == 1:
            idx, row["redis_us"] = read[0]
            row["clean"] &= idx > previous_read
            previous_read = idx
        else:
            row["clean"] = False
        pair = records[trace]
        if [e[0] for e in pair] == [1, 2] and pair[0][1] == pair[1][1]:
            _, who, end, state = pair[1]
            row["clean"] &= (
                who["RequestId"] not in requests and start <= pair[0][2] <= end
            )
            requests.add(who["RequestId"])
            channels.add(who["ConnectionId"])
            row["clean"] &= len(channels) == 1
            row["server_ms"] = float(state["ElapsedMilliseconds"])
            row["http"] = state["StatusCode"]
            if end >= start:
                row["logged_ms"] = round((end - start) / 1e6, 6)
        else:
            row["clean"] = False
        rows.append(row)
    return rows


def collect(folder):
    samples = [
        json.loads(raw) for raw in (folder / "client.jsonl").read_bytes().splitlines()
    ]
    return join(
        samples,
        (folder / "server.jsonl").read_text(encoding="utf8"),
        (folder / "redis.json").read_bytes(),
    )


def archive(folder):
    rows = collect(folder)
    return {"rows": rows, "result": replay.replay(rows)}
