"""Replay request-scoped filtering on the measured serial loopback log stream."""

import csv
import json
import re
from datetime import UTC, datetime
from types import SimpleNamespace

from scripts import causal_log_collect as c
from scripts.log_window_repro import _load

ARMS = ("A", "B", "C", "D", "E")
HEAD = (
    "request",
    "order",
    "same_ms",
    *(f"{arm}_{k}" for arm in ARMS for k in ("lines", "view")),
)


def binding(raw, data):
    if set(raw) != set(c.ROLES):
        raise ValueError("log streams")
    merged = {}
    for role in c.ROLES:
        merged.update(c.parse(raw[role], role, complete=True))
    origin = (min(min(w, t) for w, _, t, _ in merged.values()) // c.NS - 1) * c.NS
    bases = {"server": merged[1][1], "client": merged[0][1]}
    if len(data["rows"]) != len(merged):
        raise ValueError("different log size")
    for i, (w, m, t, _) in merged.items():
        if data["rows"][i] != [w - origin, m - bases[c.source(i)], t - origin]:
            raise ValueError("not the same capture")
    return merged


def content(log):
    return f"{log.container}: {log.content}"


def body(api, parsed, params):
    dummy = SimpleNamespace(
        _fetch_kubectl_logs=lambda p, previous: (
            api._parse_kubectl_logs(None, "") if previous else parsed
        )
    )
    result = api.fetch_pod_logs(dummy, params)
    if result.status != "success":
        raise ValueError("incomplete display")
    return result.data


def project(lines, matcher):
    view = []
    for v in lines:
        if matcher.search(v.content):
            _request, phase, _, _ = json.loads(v.content)
            if c.source(phase) != v.container or phase in view:
                raise ValueError("changed association")
            view.append(phase)
    return len(lines), "".join(str(n) for n in view) or "-"


def read(api, parsed, at, until, key, *, check=False):
    params = {"namespace": "trial", "pod_name": "clock-sequence"}
    match = re.compile(r"^\[" + str(key) + r", ")
    window = {"start_time": at, "end_time": until}

    def selected(**filters):
        p = api.FetchPodLogsParams(**params, **filters)
        values = api.filter_logs(list(parsed.logs), p)[0]
        if check:
            display = body(api, parsed, p)
            lines = [content(v) for v in values]
            if display.splitlines()[: len(lines)] != lines:
                raise ValueError("display mismatch")
            if p.filter and (
                "Matched: 4 logs" not in display
                or f"Showing all {len(values)} filtered logs" not in display
            ):
                raise ValueError("unexpected metadata")
        return values

    a = selected(filter=match.pattern, limit=20, **window)
    b = selected(filter=match.pattern, limit=20)
    # A tool variant with per-stream input order. No global order is claimed.
    native = [v for v in parsed.logs if match.search(v.content)]
    d = selected(limit=20, **window)
    e = selected(**window)
    if len(b) != 4 or len(native) != 4 or d != e[-20:]:
        raise ValueError("incomplete comparison")
    return (
        int(len({v.timestamp_ms for v in b}) < 4),
        *(value for branch in (a, b, native, d, e) for value in project(branch, match)),
    )


def replay(api, raw, data):
    merged = binding(raw, data)
    bound = (
        max(
            c.stamp(line.split(" ", 1)[0])
            for text in raw.values()
            for line in text.splitlines()
        )
        // c.NS
        + 1
    )
    until = datetime.fromtimestamp(bound, UTC).strftime("%Y-%m-%dT%H:%M:%SZ")
    yield HEAD
    for roles in (c.ROLES, c.ROLES[::-1]):
        lines = [
            f"[clock-sequence/{r}] {line}"
            for r in roles
            for line in raw[r].splitlines()
        ]
        parsed = api._parse_kubectl_logs(None, "\n".join(lines))
        if len(parsed.logs) != 1202 or not parsed.has_multiple_containers:
            raise ValueError("expected 1200 events and 2 end markers")
        for key in range(1, 301):
            yield (
                key,
                roles[0],
                *read(
                    api,
                    parsed,
                    merged[4 * (key - 1)][3],
                    until,
                    key,
                    check=key in (63, 100, 223),
                ),
            )


# Terminal 'done' messages retain a slot in the unfiltered page. These are the
# prefix offsets of those two control lines on the same epoch as CAUSAL_LOG.json.
DONE_MS = {"client": 57001, "server": 57001}


def prefixes(data):
    grids = {}
    for role in c.ROLES:
        stream = [
            (v[2] // 10**6, i)
            for i, v in enumerate(data["rows"])
            if c.source(i) == role
        ]
        stream.append((DONE_MS[role], -1))
        grids[role] = stream
    return {
        r: sorted(grids[r] + grids[o], key=lambda z: z[0])
        for r, o in (c.ROLES, c.ROLES[::-1])
    }


def verify(path, lab):
    data = json.loads((lab / "CAUSAL_LOG.json").read_text(encoding="utf8"))
    full = prefixes(data)
    results = {}
    with path.open(encoding="utf8", newline="") as f:
        reader = csv.DictReader(f)
        if tuple(reader.fieldnames) != HEAD:
            raise ValueError("wrong columns")
        for row in reader:
            i = int(row["request"])
            role = row["order"]
            if role not in c.ROLES or i not in range(1, 301) or (i, role) in results:
                raise ValueError("invalid identity")
            times = [v[2] // 10**6 for v in data["rows"][4 * (i - 1) : 4 * i]]
            native = [0, 3, 1, 2] if role == "client" else [1, 2, 0, 3]
            start = times[0] // 1000 * 1000
            ordered = sorted(native, key=times.__getitem__)
            within = [j for j in ordered if times[j] >= start]
            if row["same_ms"] != str(int(len(set(times)) < 4)):
                raise ValueError("different precision")
            for name, values in (
                ("A", within),
                ("B", ordered),
                ("C", native),
                ("E", within),
            ):
                if row[f"{name}_view"] != "".join(map(str, values)) or (
                    name != "E" and int(row[f"{name}_lines"]) != len(values)
                ):
                    raise ValueError("different request projection")
            entire = [idx for t, idx in full[role] if t >= start]
            tail = entire[-20:]
            actual = "".join(str(idx % 4) for idx in tail if idx // 4 == i - 1) or "-"
            if (
                len(entire) != int(row["E_lines"])
                or row["D_view"] != actual
                or int(row["D_lines"]) != len(tail)
            ):
                raise ValueError("not the end of the page")
            if not row["E_view"].endswith(row["D_view"].replace("-", "")):
                raise ValueError("unexpected truncation")
            results[i, role] = row
    if len(results) != 600:
        raise ValueError("missing pairs")
    return results


def export(source, raw_path, output):
    data = json.loads((output.parent / "CAUSAL_LOG.json").read_text(encoding="utf8"))
    raw = json.loads(raw_path.read_text(encoding="utf8"))
    rows = list(replay(_load(source), raw, data))
    with output.open("x", encoding="utf8", newline="") as f:
        csv.writer(f, lineterminator="\n").writerows(rows)
    return verify(output, output.parent)


def summary(lab):
    rows = verify(lab / "CAUSAL_LOG_REPLAY.csv", lab)

    def stats(arm, role):
        sample = [rows[i, role] for i in range(1, 301)]
        views = [v[arm + "_view"] for v in sample]
        return {
            "lines": sum(int(v[arm + "_lines"]) for v in sample),
            "received": sum("3" in x for x in views),
            "complete": sum(len(x) == 4 for x in views),
            "client_pair": sum(
                "0" in x and "3" in x and x.index("0") < x.index("3") for x in views
            ),
            "server_pair": sum(
                "1" in x and "2" in x and x.index("1") < x.index("2") for x in views
            ),
            "protocol_order": views.count("0123") if arm != "C" else None,
        }

    return {
        "ordering": {role: {arm: stats(arm, role) for arm in ARMS} for role in c.ROLES},
        "tied": sum(int(rows[i, "client"]["same_ms"]) for i in range(1, 301)),
        "order_sensitive": sum(
            rows[i, "client"]["B_view"] != rows[i, "server"]["B_view"]
            for i in range(1, 301)
        ),
        "lost": [i for i in range(1, 301) if "3" not in rows[i, "client"]["A_view"]],
    }


if __name__ == "__main__":
    from pathlib import Path

    print(json.dumps(summary(Path(__file__).resolve().parents[1] / "docs"), indent=2))
