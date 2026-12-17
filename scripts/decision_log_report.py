"""Check the same V4 denial against two actually dispatched synthetic Holmes traces."""

from __future__ import annotations

import json
from collections import Counter
from copy import deepcopy
from itertools import product

from scripts import log_stages_repro as pages
from scripts import log_status_repro as status
from triage import log_coverage, trajectory, visible_failures, wording

DENIAL = "日志中没有 HTTP 500"
QUALIFIED = "取样时日志无错误"


def _require(condition):
    if not condition:
        raise ValueError("inconsistent fixed report investigation")


def _page(api, code, *, later=False, peer=False):
    params = {
        "namespace": "boutique",
        "pod_name": pages.POD,
        "start_time": pages.pinned._at(0),
        "end_time": pages.pinned._at(1000),
        "filter": "irrelevant" if peer else "request complete",
        "exclude_filter": None,
        "limit": 5,
    }
    ms = 750 if later else 250
    row = status._done(
        ms, "http_500" if code == 500 else "healthy", code, request="q-late" if later else "q-first"
    )
    text = f"[{pages.POD}/server] {pages.pinned._at(ms)} {row.text}"
    return pages.render_wire(api, params, text, clock=pages._Clock)


class Sample:
    def __init__(self, api, first, second, *, why=DENIAL):
        self.first = _page(api, first)
        self.second = _page(api, second, later=True)
        self.peer = _page(api, first, peer=True)
        self.answer = json.dumps(
            {
                "root_causes": [],
                "not_causes": [{"object": "frontend", "why": why}],
                "unexplained": [],
                "explanation": "原因待核实。",
            },
            ensure_ascii=False,
        )
        self.raw = None
        self.claim = None

    def capture(self, env):
        _require(self.raw is None and env.history[-1]["content"] == self.answer)
        self.raw = {"messages": env.history, "tool_calls": env.completed, "result": self.answer}
        self.claim = env.guard.latest.get("log_claim")


def _inspect(raw):
    """Map review references (return order) back to issue order via the actual call ID."""
    saved = deepcopy(raw)
    trace = trajectory.review(raw)
    _require(trace["state"] in ("review", "no_flags") and trace["turns"] == 3)
    ordered = [row["id"] for m in raw["messages"] for row in m.get("tool_calls") or ()]
    completed = [row["tool_call_id"] for row in raw["tool_calls"]]
    _require(
        len(completed) == len(ordered) == 3 and set(ordered) == set(completed) == {"early", "peer", "late"}
    )
    pages_seen = {}
    for page in visible_failures.page_facts(raw, trace):
        if not page["shown"]:
            continue
        _require(page["usable"] == page["shown"] == 1 and page["http_500"] in (0, 1))
        slot = page["call"]
        _require(1 <= slot <= len(completed))
        label = completed[slot - 1]
        _require(label not in pages_seen and label in ("early", "late"))
        _require(page["visible_from"] == (2 if label == "early" else 3))
        pages_seen[label] = page["http_500"]
    conflicts = [item for item in trace["findings"] if item["code"] == "visible_log_conflict"]
    _require(len(conflicts) <= 1)
    target = None
    if conflicts:
        (finding,) = conflicts
        _require(
            finding["claim"] == "not_causes.0"
            and finding["action"] == "check"
            and finding["service"] == "frontend"
        )
        (slot,) = finding["calls"]
        _require(1 <= slot <= len(completed))
        label = completed[slot - 1]
        _require(pages_seen.get(label) == 1)
        target = (label, ordered.index(label) + 1, slot)
    view = log_coverage.inspect(raw, trace)
    plan = wording.plan(raw, trace, None, view, None)
    preview = wording.preview(raw, plan)
    if preview:
        (change,) = preview["fields"]
        _require(target and change["field"] == "not_causes.0.why" and change["removed"] == DENIAL)
        _require("HTTP 500" in change["inserted"] and "待核实" in change["inserted"])
    _require(raw == saved)
    return pages_seen, target, bool(preview)


def _check(raw, expected, *, position, reverse, qualified):
    seen, target, draft = _inspect(raw)
    _require(seen == expected)
    hit = next((label for label in ("early", "late") if seen.get(label)), None)
    if qualified or not hit:
        _require(target is None and not draft)
    else:
        issued = position if hit == "early" else 3
        slot = 3 - position if hit == "early" and reverse else issued
        _require(target == (hit, issued, slot) and draft)
    return {"pages": seen, "counterexample": target, "draft": draft}


def _host(claim, hit, blocked, position):
    if not hit and not blocked:
        _require(claim is None)
        return "silent"
    witness = None
    if hit:
        witness = {"turn": 1 if hit[0] == "early" else 2, "issued": hit[1], "completion_line": 1}
    _require(
        claim
        == {
            "version": 1,
            "source": position,
            "field": "not_causes.0.why",
            "measure": "http_500",
            "state": "counterexample" if hit else "incomplete",
            "witness": witness,
            "missing": [{"turn": 2, "issued": 3}] if blocked else [],
        }
    )
    if hit and blocked:
        return "both"
    return "counterexample_only" if hit else "gap_only"


def compare(ctx, arm, observer, *, live=False):
    checks = Counter()
    sums = {"observe": Counter(), "adopt": Counter(), "paired": Counter(), "qualified": Counter()}
    for position, reverse, first in product((1, 2), (False, True), (200, 500)):
        hidden = []
        for second, omit in product((200, 500), (False, True)):
            runs = []
            answers = []
            for name, adopt in (("observe", False), ("adopt", True)):
                sample = Sample(ctx.logs, first, second)
                note = observer()
                _, blocked, cost = arm(
                    ctx,
                    True,
                    True,
                    omit,
                    adopt,
                    position=position,
                    reverse=reverse,
                    before_completion=note,
                    sample=sample,
                )
                _require(blocked == (adopt and not omit) and cost == 1 + int(adopt) + int(not blocked))
                gap = note.verify(position, blocked)
                expected = {}
                if adopt:
                    expected["early"] = int(first == 500)
                if not blocked:
                    expected["late"] = int(second == 500)
                result = _check(sample.raw, expected, position=position, reverse=reverse, qualified=False)
                hit = result["counterexample"]
                if adopt:
                    checks[_host(sample.claim, hit, blocked, position)] += 1
                else:
                    _require(sample.claim is None)
                sums[name].update(
                    streams=1,
                    requests=3,
                    reads=cost,
                    pages=len(expected),
                    conflicts=int(bool(hit)),
                    previews=int(result["draft"]),
                    early_refs=int(bool(hit and hit[0] == "early")),
                    reordered_refs=int(bool(hit and hit[1] != hit[2])),
                    gaps=int(bool(gap)),
                )
                answers.append(sample.raw["result"])
                runs.append(bool(hit))
                if blocked:
                    hidden.append((result, gap, sample.claim))
            _require(answers[0] == answers[1])
            a, b = runs
            sums["paired"].update(
                pairs=1,
                gained=int(b and not a),
                lost=int(a and not b),
                both=int(a and b),
                neither=int(not a and not b),
            )
        _require(len(hidden) == 2 and hidden[0] == hidden[1])
        sums["paired"].update(hidden_pairs=1)
    for position, reverse in product((1, 2), (False, True)):
        sample = Sample(ctx.logs, 500, 500, why=QUALIFIED)
        _, blocked, reads = arm(ctx, True, True, True, True, position=position, reverse=reverse, sample=sample)
        _require(not blocked and reads == 3)
        result = _check(sample.raw, {"early": 1, "late": 1}, position=position, reverse=reverse, qualified=True)
        _require(sample.claim is None)
        sums["qualified"].update(
            streams=1,
            requests=3,
            reads=reads,
            conflicts=int(bool(result["counterexample"])),
            previews=int(result["draft"]),
        )
    _require(sums["paired"] == Counter(pairs=32, gained=8, lost=4, both=12, neither=8, hidden_pairs=8))
    _require(checks == Counter(counterexample_only=12, gap_only=8, both=8, silent=4))
    if live:
        sums["host"] = checks
    return sums
