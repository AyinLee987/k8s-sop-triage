"""Compare three treatments at a known change boundary on a synthetic Holmes backend.

The first batch uses valid alternative projections. A second batch refreshes
one side, always leaving the manipulated side hidden. Only fixed projections
from this file may enter the pinned tool. No model or cluster is used.
"""

from __future__ import annotations

import argparse
import json
import sys
from collections import Counter
from copy import deepcopy
from pathlib import Path

if not __package__:
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from scripts import dispatch_pool_controls as workers
from scripts import service_decision_dispatch as trial
from scripts import service_pair_controls as controls
from scripts import service_partial_dispatch as partial
from triage import dispatch_response, holmes_io, service_assist

# Separate what actually changed from what the prefix reader believes.
_CHANGES = {
    "selector": ("service", "selector_difference"),
    "service_target": ("service", "service_port_difference"),
    "slice_port": ("slice", "slice_port_difference"),
    "unknown_ready": ("slice", "review"),
}
_ARMS = ("all_history", "boundary_only", "boundary_and_read")


def _require(ok):
    if not ok:
        raise ValueError("unexpected Service change control")


def _matrix():
    for number, name in enumerate(controls._PORTS):
        for side in trial._SIDES:
            yield name, side, "aligned", "aligned", bool(number % 2)
        for mode, (side, _) in _CHANGES.items():
            yield name, side, "aligned", mode, bool(number % 2)
            yield name, side, mode, "aligned", not bool(number % 2)


def _snapshot(name, mode):
    data = controls._fixtures(name, "aligned")
    svc = data["services"][0][0]["spec"]
    row = data["endpointslices"][0][0]
    if mode == "selector":
        svc["selector"]["app"] = "cartservice" if name != "cartservice" else "paymentservice"
    elif mode == "service_target":
        svc["ports"][0]["targetPort"] += 1
    elif mode == "slice_port":
        row["ports"][0]["port"] += 1
    elif mode == "unknown_ready":
        row["endpoints"][0]["conditions"] = {}
    else:
        _require(mode == "aligned")
    return data


def _args(name, side, old):
    args = controls._fixed(name, trial._KINDS[side])
    if old:
        args["jq_expr"] = partial._FIELDS[side + "_full"][1]
    return args


def _batch(name, sides, old=False):
    calls = []
    for side in sides:
        fn = {"name": trial._TOOL, "arguments": json.dumps(_args(name, side, old))}
        calls.append({"id": ("old-" if old else "now-") + side, "type": "function", "function": fn})
    return {"role": "assistant", "tool_calls": calls}


class _Pool(workers._Pool):
    def _choose(self, initial, expected):
        # This experiment only appends independent batches. Never edit a model response.
        _require(holmes_io._same_json(initial.model_dump(**dispatch_response._WIRE), expected))
        return initial


class _Session:
    def __init__(self, api, folder, template, pool, name):
        self.api, self.folder, self.template, self.pool, self.name = api, folder, template, pool, name
        self.history = []

    def send(self, batch, fixtures, sides, *, old=False, omit_slice_ports=False):
        _require(len(batch["tool_calls"]) == len(sides))
        allowed = {}
        for call, side in zip(batch["tool_calls"], sides):
            fn = call["function"]
            args = _args(self.name, side, old)
            if omit_slice_ports and side == "slice":
                args["jq_expr"] = partial._FIELDS["slice_partial"][1]
            _require(
                fn["name"] == trial._TOOL
                and holmes_io._same_json(holmes_io.parse_object(fn["arguments"]), args)
            )
            allowed[call["id"]] = (side, args)

        def backend(label, params):
            side, fixed = allowed.pop(label)
            _require(holmes_io._same_json(params, controls.queries._compact(fixed)))
            kind = fixed["kind"]
            pages = fixtures[kind]
            out = controls.paged.reply(
                self.folder, self.template, fixed, controls._path(self.name, kind), pages
            )
            rows = trial._rows(side, pages)
            if omit_slice_ports and side == "slice":
                for row in rows:
                    del row["ports"]
            _require(holmes_io._same_json(holmes_io.parse_object(out)["results"], rows))
            return out

        start = len(self.history)
        self.pool.send(self.api, batch, deepcopy(batch), self.history, backend)
        _require(not allowed and len(self.history) == start + len(sides))
        return self.history[start:]


def _truth(mode):
    return "matched" if mode == "aligned" else _CHANGES[mode][1]


def _score(outcome, truth):
    if truth == "review":
        return "required_review" if outcome == "review" else "unsupported"
    if outcome == "review":
        return "missed"
    return "correct" if outcome == truth else "wrong"


def _no_send(_):
    raise ValueError("unexpected continuation")


def _case(session, hidden, old, new):
    name = session.name
    messages = session.pool.messages
    visible = next(s for s in trial._SIDES if s != hidden)
    before, after = _snapshot(name, old), _snapshot(name, new)
    _require(before[trial._KINDS[visible]] == after[trial._KINDS[visible]])
    _require((before == after) == (old == new))
    session.send(_batch(name, trial._SIDES, True), before, trial._SIDES, old=True)
    session.send(_batch(name, [visible]), after, [visible])
    prefix = deepcopy(messages)
    baseline = service_assist.run(messages, name, budget=1, dispatch_batch=_no_send)
    limited = service_assist.run(messages, name, budget=0, since_turn=2, dispatch_batch=_no_send)
    _require(baseline.state == limited.state == "idle" and holmes_io._same_json(messages, prefix))
    _require(limited.summary["deferred"] == [hidden] and not limited.summary["evidence"][hidden])

    def send(batch):
        return session.send(batch, after, [hidden])

    checked = service_assist.run(messages, name, budget=1, since_turn=2, dispatch_batch=send)
    _require(checked.state == "checked" and checked.offered == 1 and len(session.history) == 4)
    summary = checked.summary
    _require(
        summary["selected"] == [hidden]
        and summary["evidence"]
        == {
            visible: [{"issued": 3, "turn": 2, "visible_from": 3}],
            hidden: [{"issued": 4, "turn": 3, "visible_from": 4}],
        }
    )
    shown = [trial._outcome(c.summary) for c in (baseline, limited, checked)]
    _require(shown == [_truth(old), "review", _truth(new)])
    _require(
        summary["need"]
        == {
            "service_target": "review_mapping",
            "slice_port": "review_difference",
            "unknown_ready": "review_members",
        }.get(new, "matched")
    )
    args = messages[-2]["tool_calls"][0]["function"]["arguments"]
    rows = {}
    for arm, outcome in zip(_ARMS, shown):
        active = arm == "boundary_and_read"
        row = Counter(
            cases=1,
            additional_calls=int(active),
            arguments_bytes=len(args.encode()) if active else 0,
            reply_bytes=len(messages[-1]["content"].encode()) if active else 0,
        )
        row[_score(outcome, _truth(new))] += 1
        rows[arm] = row
    return rows


def experiment(api, folder, template, make_pool):
    def group():
        return {arm: Counter() for arm in _ARMS}

    totals = group()
    profiles = {k: group() for k in ("onset", "recovery", "stable")}
    counts = Counter()
    for name, hidden, old, new, reverse in _matrix():
        session = _Session(api, folder, template, make_pool(reverse), name)
        rows = _case(session, hidden, old, new)
        category = "stable" if old == new else "onset" if old == "aligned" else "recovery"
        for arm, row in rows.items():
            totals[arm].update(row)
            profiles[category][arm].update(row)
        counts.update(cases=1, dispatches=len(session.history), reversed_first_batches=int(reverse))
    _require(not api.counts.errors and not api.counts.backend_calls)
    return {
        "version": 1,
        "synthetic": True,
        "holmes_commit": controls.upstream.SHA,
        "jq_version": controls.endpoint_controls._VERSION,
        "summary": {"services": len(controls._PORTS), "model_calls": 0, **counts, "arms": totals},
        "profiles": profiles,
    }


def reproduce(source, jq):
    template = controls.queries._templates(source)["jq"]
    api = controls.coach_dispatch._dispatcher(source)
    drive = workers.ordered._compile(source, type(api.structured_type(status="success").status))

    def pool(reverse):
        return _Pool(drive, reverse=reverse, adopt=False, projections_only=False)

    with controls.table._sandbox(jq, query_tools=True) as folder:
        return experiment(api, folder, template, pool)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    for key in ("source", "jq", "out"):
        parser.add_argument("--" + key, type=Path, required=True)
    args = parser.parse_args(argv)
    if args.out.exists() or args.out.is_symlink():
        parser.error("use a fresh output path")
    try:
        result = reproduce(args.source, args.jq)
        encoded = json.dumps(result, allow_nan=False, sort_keys=True, indent=2) + "\n"
        with args.out.open("x", encoding="utf8", newline="\n") as f:
            f.write(encoded)
    except Exception:  # noqa: BLE001 - keep upstream errors private
        parser.exit(2, "Could not verify the Service change experiment.\n")
    print(json.dumps(result["summary"]))


if __name__ == "__main__":
    main()
