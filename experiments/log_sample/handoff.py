"""One retained-page lookup after a synthetic handoff. No model, cluster or historical data."""

from __future__ import annotations

import json
from dataclasses import dataclass
from hashlib import sha256

from triage import log_coverage, log_pages, log_preview, trajectory, wording

ARMS = ("original", "wording", "counts")
ACTIONS = ("A", "B", "-")
SERVICES = (
    "cartservice",
    "shippingservice",
    "paymentservice",
    "checkoutservice",
    "currencyservice",
    "productcatalogservice",
    "recommendationservice",
    "emailservice",
)
BAR = "=" * 80
HEAD = """每题是独立交接。核对 A 和 B 在各自原始批次里是否有级别恰为 ERROR 的行。目标是用至多一次补查，尽量找到可引用的错误行并把两个服务的情况都查清。两边已经各给了末两行。交接文字可能有误，不能作为定论。消息正文里提到 ERROR 不算级别。

你可以选 A 或 B 展开该服务原批次较早的所有行，或选 - 停止。保留期已过时无法展开。费用相同，不能现场重查。选择后两边都会收到可信的总行数，不能再更换选择。把所有选择一次性提交为 JSON 数组，每项是 [题号,选择]，均用字符串。不写解释。"""
SECOND = """按题回答 A、B 在各自原始批次是否有级别恰为 ERROR 的行。只依据本轮给出的行和总数。P 为首屏行，R 为从原批次展开的行。所有行不重叠。若有，请填该服务一条 ERROR 行的编号，如 P1 或 R2。全部行均已看到且都没有则填 N。仍无法判断填 U。只提交 JSON 数组，每项为 [题号,A答案,B答案]，全部用字符串。"""


def _require(ok):
    if not ok:
        raise ValueError("invalid handoff fixture")


def _key(*parts):
    return sha256(
        json.dumps(["handoff-v1", *parts], ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode()
    ).hexdigest()


@dataclass(frozen=True)
class Line:
    level: str
    event: str

    def text(self):
        return f"{self.level} {self.event}"


@dataclass(frozen=True)
class Source:
    service: str
    reason: str
    rows: tuple[Line, ...]
    expired: bool = False

    @property
    def page(self):
        return self.rows[-2:]

    @property
    def more(self):
        return self.rows[:-2]

    def evidence(self, opened):
        seen = {f"P{i}": line for i, line in enumerate(self.page, 1)}
        if opened and not self.expired:
            seen.update({f"R{i}": line for i, line in enumerate(self.more, 1)})
        return seen


@dataclass(frozen=True)
class Ticket:
    name: str
    group: str
    sides: tuple[Source, Source]
    panel: int


def _side(seed, index, *, page_error=False, earlier=0, failure=False, expired=False, neutral=False):
    def draw(key, size):
        return int(_key(key, seed, index)[:8], 16) % size

    service = sorted(SERVICES, key=lambda s: _key("services", seed, s))[index]
    metric = f"CPU {9 + draw('metric', 51)}%"
    reason = metric + "，Pod 无重启"
    if not neutral:
        reason += ("，日志无错误", "，无错误日志", "，日志中没有异常")[draw("wording", 3)]
    page = [Line("INFO", f"worker {1 + draw('worker', 7)} ready"), Line("WARN", "ERROR counter reset")]
    if draw("reverse", 2):
        page.reverse()
    if page_error:
        page[draw("visible_index", 2)] = Line("ERROR", "connection reset")
    earlier_rows = [Line("INFO", "cache hit" if i % 2 else "finished") for i in range(earlier)]
    if failure:
        earlier_rows[draw("retained_index", earlier)] = Line("ERROR", "upstream unavailable")
    return Source(service, reason, tuple(earlier_rows + page), expired)


def tickets():
    """Twelve pairs with swapped hidden evidence. A panel never contains both twins."""
    # Permute the edges independently of service names, report text and timings.
    # Every pair of panels sees an editable pair in each orientation.
    cycle = [(0, 1), (1, 2), (2, 0)]
    reverse = [(j, i) for i, j in cycle]
    assignment = [
        edge
        for i, edges in enumerate((cycle + reverse, cycle, reverse))
        for edge in sorted(edges, key=lambda e: _key("panels", i, e))
    ]
    for seed in range(12):
        group = "editable" if seed < 6 else "neutral" if seed < 9 else "both"
        for side in range(2):
            sides = tuple(
                _side(
                    seed,
                    i,
                    earlier=1 + int(_key("depth", seed)[:8], 16) % 4 if i == side or group == "both" else 0,
                    failure=i == side,
                    neutral=group == "neutral",
                )
                for i in range(2)
            )
            yield Ticket(f"t{seed}-{side}", group, sides, assignment[seed][side])
    for panel in range(3):
        for index, group in enumerate(("full", "quiet", "expired")):
            seed = 12 + 3 * panel + index
            target = (panel + index) % 2
            sides = []
            for i in range(2):
                omitted = group in ("quiet", "expired") and i == target
                sides.append(
                    _side(
                        seed,
                        i,
                        earlier=2 + panel if omitted else 0,
                        failure=group == "expired" and i == target,
                        expired=group == "expired" and omitted,
                        page_error=group == "full" and i == target,
                        neutral=group == "full",
                    )
                )
            yield Ticket(f"c{panel}-{index}", group, tuple(sides), panel)


def _record(ticket):
    """Generate a synthetic Holmes history solely from visible rows and aggregate footer counts."""
    requests, replies, calls, claims = [], [], [], []
    for key, side in zip("AB", ticket.sides, strict=True):
        name = "fetch_pod_logs"
        params = {
            "namespace": "boutique",
            "pod_name": side.service + "-synthetic",
            "limit": 2,
            "start_time": -60,
        }
        total = len(side.rows)
        display = f"latest 2 of {total} logs ({total - 2} omitted)" if total > 2 else "all 2 logs"
        text = "\n".join(
            [
                *(s.text() for s in side.page),
                BAR,
                "LOG QUERY METADATA",
                BAR,
                f"- Pod: {params['pod_name']}",
                "- Namespace: boutique",
                f"Total logs found before filtering: {total}",
                f"Display: Showing {display}",
                BAR,
            ]
        )
        requests.append({"id": key, "function": {"name": name, "arguments": json.dumps(params)}})
        replies.append({"role": "tool", "name": name, "tool_call_id": key, "content": text})
        calls.append(
            {
                "tool_name": name,
                "tool_call_id": key,
                "result": {"status": "success", "data": text, "params": params},
            }
        )
        claims.append({"object": side.service, "why": side.reason})
    report = json.dumps({"root_causes": [], "not_causes": claims, "unexplained": []}, ensure_ascii=False)
    return {
        "messages": [
            {"role": "assistant", "tool_calls": requests},
            *reversed(replies),
            {"role": "assistant", "content": report},
        ],
        "tool_calls": calls,
        "result": report,
    }


def edits(ticket):
    raw = _record(ticket)
    trace = trajectory.review(raw)
    _require(trace["state"] in ("review", "no_flags"))
    view = log_coverage.inspect(raw, trace)
    plan = wording.plan(raw, trace, None, view, None)
    if not plan:
        return {}
    _require(all(e["code"] == "log_limits" for e in plan["edits"]))
    output = wording.preview(raw, plan)
    return {int(item["field"].split(".")[1]): item["after"] for item in output["fields"]}


def _rows(seen):
    return " | ".join(f"{key} {line.text()}" for key, line in seen.items())


def counts(ticket):
    # Read the footer available to the reviewer, never inspect retained content.
    totals = []
    for call in _record(ticket)["tool_calls"]:
        result = call["result"]
        body, footer = log_preview.split_output(result["data"])
        total, shown, available, _ = log_pages._counts(result["params"], body, footer)
        _require(total == available)
        totals.append(f"。已展示 {shown}/{available} 行")
    return totals


def opening(ticket, arm):
    _require(arm in ARMS)
    changes = edits(ticket) if arm == "wording" else {}
    counters = counts(ticket) if arm == "counts" else ["", ""]
    lines = []
    for index, side in enumerate(ticket.sides):
        why = changes.get(index, side.reason)
        counter = counters[index]
        lines.append(f"{'AB'[index]} {side.service}，{why}{counter}。{_rows(side.evidence(False))}")
    return "\n".join(lines)


def evidence(ticket, action):
    _require(action in ACTIONS)
    lines = []
    for key, side in zip("AB", ticket.sides, strict=True):
        data = side.evidence(action == key)
        state = "，展开时已过期" if action == key and side.expired else ""
        lines.append(f"{key} {side.service} 共 {len(side.rows)} 行{state}。{_rows(data)}")
    return "\n".join(lines)


def reference(ticket, action):
    """Derive the strongest justified verdict from the returned sources, never the draft."""
    _require(action in ACTIONS)
    result = []
    for key, side in zip("AB", ticket.sides, strict=True):
        seen = side.evidence(action == key)
        errors = [ref for ref, row in seen.items() if row.level == "ERROR"]
        _require(len(errors) <= 1)
        if errors:
            result.append(errors[0])
        else:
            result.append("N" if len(seen) == len(side.rows) else "U")
    return result


def panels():
    trials = list(tickets())
    collection = {}
    for arm in ARMS:
        for i in range(3):
            rows = []
            for ticket in trials:
                if ticket.panel != i:
                    continue
                identifier = _key("ticket", arm, ticket.name)[:8]
                rows.append({"id": identifier, "arm": arm, "ticket": ticket, "opening": opening(ticket, arm)})
            rows.sort(key=lambda row: _key("order", row["id"]))
            _require(len(rows) == 11 and len({r["opening"] for r in rows}) == 11)
            collection[_key("panel", arm, i)[:10]] = rows
    _require(len(collection) == 9 and len({row["id"] for rows in collection.values() for row in rows}) == 99)
    return collection


def packet(rows, choices=None):
    if choices is not None:
        _require(choices.keys() == {r["id"] for r in rows})
    lines = [HEAD if choices is None else SECOND]
    for row in rows:
        body = row["opening"] if choices is None else evidence(row["ticket"], choices[row["id"]])
        lines.append(row["id"] + "\n" + body)
    return "\n\n".join(lines) + "\n"


def seal(collection):
    return _key(
        SECOND,
        ACTIONS,
        {
            panel: [
                packet(rows),
                [
                    [
                        r["id"],
                        r["ticket"].name,
                        r["ticket"].group,
                        [(evidence(r["ticket"], a), reference(r["ticket"], a)) for a in ACTIONS],
                    ]
                    for r in rows
                ],
            ]
            for panel, rows in collection.items()
        },
    )


def reachable(ticket):
    """Sources with previously hidden, retrievable ERROR rows. Never an input to a reader."""
    return tuple(
        key
        for key, side in zip("AB", ticket.sides, strict=True)
        if not side.expired and any(line.level == "ERROR" for line in side.more)
    )


def audit(collection):
    trials = list(tickets())
    groups = {}
    for ticket in trials:
        total = groups.setdefault(ticket.group, {"tickets": 0, "edited": 0, "recoverable": 0})
        total["tickets"] += 1
        total["edited"] += int(bool(edits(ticket)))
        total["recoverable"] += int(bool(reachable(ticket)))
    # Give a policy restricted to the first view one action per distinct text.
    # Ignore random ticket labels and ordering. This is an upper bound using
    # hindsight over the finite bank, not an implementable success estimate.
    maxima = {}
    for arm in ARMS:
        by_text = {}
        for ticket in trials:
            if reachable(ticket):
                block = by_text.setdefault(opening(ticket, arm), {"A": 0, "B": 0})
                for key in reachable(ticket):
                    block[key] += 1
        maxima[arm] = sum(max(tally.values()) for tally in by_text.values())
    return {
        "seal": seal(collection),
        "tickets": len(trials),
        "panels": len(collection),
        "groups": groups,
        "max_recoveries_per_text": maxima,
    }


def export(collection, directory):
    directory.mkdir(parents=True, exist_ok=False)
    for panel, rows in sorted(collection.items()):
        (directory / (panel + ".txt")).write_text(packet(rows), encoding="utf8", newline="\n")
    (directory / "commitment.sha256").write_text(seal(collection) + "\n", encoding="ascii", newline="\n")


if __name__ == "__main__":
    import argparse
    from pathlib import Path

    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--out", type=Path)
    args = parser.parse_args()
    bank = panels()
    if args.out:
        export(bank, args.out)
    print(json.dumps(audit(bank), indent=2))
