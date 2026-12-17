"""Exercise both projection layouts in memory. No external log source or interpreter."""

import json
from copy import deepcopy

import pytest
from test_cart_decision_dispatch import _boundary
from test_cart_decision_dispatch import logs as logs  # noqa: PLC0414 - shared fixture
from test_cart_service_assist_dispatch import Transport
from test_dispatch_response import _Model
from test_service_targets_controls import _synthetic

from scripts import cart_slice_dispatch as study


class Memory(Transport):
    def __init__(self, reverse, edit):
        super().__init__(reverse)
        self.edit = edit
        self.adopt = edit
        self.target_only = False

    def send(self, api, original, expected, history, backend):
        if len(history) == 1:
            calls = [_Model(**{**q, "function": _Model(**q["function"])}) for q in original["tool_calls"]]
            initial = _Model(role="assistant", tool_calls=calls)
            before = deepcopy(original)
            result = study.dispatch_response.prepare_cart(self.messages, initial, target_only=self.target_only)
            assert result.state == "ready"
            selected = result.message if self.edit else initial
            original = selected.model_dump(**study.dispatch_response._WIRE)
            assert initial.model_dump() == before
        super().send(api, original, expected, history, backend)


@pytest.fixture
def api(monkeypatch):
    def output(folder, template, fixed, url, pages, *, wrapped=False):
        name = fixed["field_selector"] or fixed["label_selector"]
        if name:
            return _synthetic(name.split("=")[1], fixed["kind"], pages)[2]["result"]["data"]
        assert url == study._PATH and len(pages) == 1
        expr = fixed["jq_expr"]
        assert wrapped == expr.startswith("[")
        rows = []
        for obj in pages[0]:
            meta = obj["metadata"]
            row = {
                "svc": meta["labels"]["kubernetes.io/service-name"],
                "sliceName": meta["name"],
                "members": [],
            }
            for member in obj["endpoints"]:
                record = {"addresses": member["addresses"], "ready": member["conditions"].get("ready")}
                if ",ports:.ports" in expr:
                    record["ports"] = member.get("ports")
                row["members"].append(record)
            if "slicePorts:" in expr and (" + (if" not in expr or '=="' + row["svc"] + '"' in expr):
                row["slicePorts"] = obj.get("ports")
            rows.append(row)
        values = [rows] if wrapped else rows
        return json.dumps(
            {
                "notes": [],
                "stderr": None,
                "matches_found": len(values),
                "total_items_processed": len(rows),
                "results": values,
                "scope": {
                    "resource": "endpointslices",
                    "api_version": "discovery.k8s.io/v1",
                    "namespace": "boutique",
                    "field_selector": None,
                    "label_selector": None,
                },
            }
        )

    monkeypatch.setattr(study.window.controls.paged, "reply", output)
    return _boundary()[0]


def test_shared_baseline_no_extra_log_execution_and_measured_wire_cost(api, logs):
    pools = []

    def make(reverse, edit):
        pools.append(Memory(reverse, edit))
        return pools[-1]

    result = study.experiment(api, logs, None, None, make)
    totals = result["summary"]
    assert totals["log_reads"] == len(pools) == 120 and totals["model_calls"] == 0
    assert totals["dispatches"] == len(pools) + sum(len(p.costs) for p in pools) == 384
    assert totals["cases"] == 60
    for arm, (n, hits, missed) in {
        "original": (120, 24, 24),
        "edit": (120, 48, 0),
        "followup": (144, 48, 0),
    }.items():
        values = totals["arms"][arm]
        assert values["correct"] == hits and values.get("missed", 0) == missed
        assert values["required_review"] == 12
        costs = [
            row for p in pools if p.edit == (arm == "edit") for row in p.costs[: 2 if arm == "original" else 3]
        ]
        assert len(costs) == values["reads"] == n
        assert sum(a for a, _ in costs) == values["arguments_bytes"]
        assert sum(b for _, b in costs) == values["reply_bytes"]
    for group in result["scales"].values():
        assert group["edit"]["correct"] == group["followup"]["correct"] == 24
        assert group["edit"]["arguments_bytes"] - group["original"]["arguments_bytes"] == 30 * len(study._PORTS)
    for raw in ("jq_expr", "tool_call_id", "shippingservice", "rpc error", "192.0.2.", "namespace"):
        assert raw not in json.dumps(result)


@pytest.mark.parametrize("wrapped", (False, True))
@pytest.mark.parametrize("reverse", (False, True))
@pytest.mark.parametrize("mode", study.caller._MODES)
@pytest.mark.parametrize("size", study._SIZES)
def test_untouched_rows_and_one_guarded_column_per_slice(api, logs, wrapped, reverse, mode, size):
    lines = study.caller.cart.logs_trial.retained._parse(
        logs, study.caller.cart._wire("quote"), study.caller.cart.pages._POD
    )
    results = []
    for edit in (False, True):
        pool = Memory(reverse, edit)
        session = study.window._Session(api, None, None, pool, None)
        prefix, stats = study._study(session, logs, lines, mode, size, wrapped, edit)
        assert stats["edit" if edit else "followup"]["cases"] == 1
        assert prefix == pool.messages[:2]
        assert session.name == "shippingservice"
        assert len(pool.costs) == (3 if not edit and mode in ("aligned", "slice_port") else 2)
        (call,) = [r for r in session.history if r["tool_call_id"] == "slice"]
        rows = json.loads(call["result"]["data"])["results"]
        rows = rows[0] if wrapped else rows
        assert len(rows) == size
        if edit:
            assert rows[0]["slicePorts"] is None
            assert rows[size // 2]["slicePorts"][0]["port"] == 50051 + int(mode == "slice_port")
            for row in rows:
                del row["slicePorts"]
        if wrapped:
            assert all(row["members"][0]["ports"] is None for row in rows)
        results.append(rows)
    assert results[0] == results[1]


@pytest.mark.parametrize("wrapped", (False, True))
@pytest.mark.parametrize("damage", ("identity", "count", "alias", "ready", "wrong_number"))
def test_do_not_credit_a_mutated_broad_result(api, logs, wrapped, damage, monkeypatch):
    original = study.window.controls.paged.reply

    def damaged(*args, **kw):
        raw = original(*args, **kw)
        if args[3] != study._PATH:
            return raw
        value = json.loads(raw)
        rows = value["results"][0] if wrapped else value["results"]
        if damage == "identity":
            rows[1]["svc"] = "other"
        if damage == "count":
            rows.pop()
        if damage == "alias":
            rows[0]["ports"] = rows[0].pop("slicePorts")
        if damage == "ready":
            rows[1]["members"][0]["ready"] = 1
        if damage == "wrong_number":
            rows[1]["slicePorts"][0]["port"] += 1
        return json.dumps(value)

    monkeypatch.setattr(study.window.controls.paged, "reply", damaged)
    session = study.window._Session(api, None, None, Memory(False, True), None)
    lines = study.caller.cart.logs_trial.retained._parse(
        logs, study.caller.cart._wire("quote"), study.caller.cart.pages._POD
    )
    with pytest.raises(ValueError):
        study._study(session, logs, lines, "aligned", 3, wrapped, True)


def test_no_replacement_or_uncaught_paths(monkeypatch, tmp_path, capsys):
    attempts = []

    def failure(*args, **kw):
        attempts.append(1)
        raise ValueError("private path")

    monkeypatch.setattr(study, "reproduce", failure)
    out = tmp_path / "result.json"
    args = ["--source", "a", "--logs-source", "b", "--jq", "c", "--out", str(out)]
    with pytest.raises(SystemExit):
        study.main(args)
    assert not out.exists() and "private path" not in capsys.readouterr().err
    out.write_bytes(b"keep")
    with pytest.raises(SystemExit):
        study.main(args)
    assert attempts == [1] and out.read_bytes() == b"keep"


def test_four_way_comparison_preserves_previous_results_and_counts_each_actual_request(api, logs):
    pools = []

    def make(reverse, edit):
        pools.append(Memory(reverse, edit))
        return pools[-1]

    report = study.experiment(api, logs, None, None, make, include_target=True)
    totals = report["summary"]
    assert len(pools) == totals["log_reads"] == 180
    assert totals["dispatches"] == len(pools) + sum(len(p.costs) for p in pools) == 564
    target = totals["arms"]["target"]
    assert target["reads"] == 120 and target["correct"] == 48 and target["required_review"] == 12
    assert not target.get("wrong") and not target.get("unsupported")
    assert all(len(p.costs) == 2 for p in pools if p.target_only)
    for offset in range(0, len(pools), 3):
        original, all_rows, one = pools[offset : offset + 3]
        assert one.target_only and not original.target_only and not all_rows.target_only
        assert original.messages[:2] == one.messages[:2] == all_rows.messages[:2]
    assert target["reply_bytes"] < totals["arms"]["edit"]["reply_bytes"]


@pytest.mark.parametrize("case", study._CASES)
@pytest.mark.parametrize("mode", study.caller._MODES)
@pytest.mark.parametrize("size", study._SIZES)
@pytest.mark.parametrize("wrapped", (True, False))
def test_target_only_keeps_peers_without_projecting_neighbour_ports(api, logs, case, mode, size, wrapped):
    lines = study.caller.cart.logs_trial.retained._parse(
        logs, study.caller.cart._wire(case), study.caller.cart.pages._POD
    )
    pool = Memory(not wrapped, True)
    pool.target_only = True
    session = study.window._Session(api, None, None, pool, None)
    _, report = study._study(session, logs, lines, mode, size, wrapped, True)
    assert report["target"]["reads"] == 2
    (call,) = [r for r in session.history if r["tool_call_id"] == "slice"]
    params = call["result"]["params"]
    data = json.loads(call["result"]["data"])
    rows = data["results"][0] if wrapped else data["results"]
    assert len(rows) == size
    assert sum("slicePorts" in r for r in rows) == 1
    assert all((r["svc"] == session.name) == ("slicePorts" in r) for r in rows)
    assert all(len(row["members"]) == 1 for row in rows)
    from triage import endpoint_evidence

    stats = endpoint_evidence.summarize(params, data)
    assert stats["slices_with_ports"] == 1 and stats["member_rows"] == size
    assert stats["ready_addressed"] == size - int(mode == "unknown_ready")


def test_only_the_extra_model_decision_repeats_context(api, logs):
    # A character count is sufficient to independently compare every contribution.
    pools = []

    def make(reverse, edit):
        pool = Memory(reverse, edit)
        pools.append(pool)
        return pool

    report = study.experiment(api, logs, None, None, make, include_target=True, count=len)
    arms = report["summary"]["arms"]
    for arm, offset in (("original", 0), ("edit", 1), ("target", 2), ("followup", 0)):
        packets = [p.messages[:5] if arm == "original" else p.messages for p in pools[offset::3]]

        def size(rows):
            return sum(
                len(msg.get("content", ""))
                + sum(len(q["function"]["arguments"]) for q in msg.get("tool_calls", []))
                for msg in rows
            )

        values = arms[arm]
        assert values["log_tokens"] == sum(size(p[:2]) for p in packets)
        assert values["service_tokens"] == sum(size(p[2:]) for p in packets)
        assert values["final_context_tokens"] == sum(size(p) for p in packets)
        assert values["additional_context_tokens"] == sum(size(p[:5]) for p in packets if len(p) == 7)
        assert (
            values["with_intermediate_model_tokens"]
            == values["final_context_tokens"] + values["additional_context_tokens"]
        )
        assert bool(values["additional_context_tokens"]) == (arm == "followup")
        assert values["service_tokens"] == sum(
            values[key + "_tokens"]
            for key in ("initial_arguments", "initial_replies", "extra_arguments", "extra_replies")
        )
    assert arms["followup"]["initial_replies_tokens"] == arms["original"]["initial_replies_tokens"]
    assert len({v["log_tokens"] for v in arms.values()}) == 1


@pytest.mark.parametrize("length", (0, 1, 2, 3, 4, 6, 8))
def test_no_partial_token_ledger_for_a_bad_packet_count(length):
    with pytest.raises(ValueError):
        study._meter([{}] * length, len)


def test_invalid_vocabulary_fails_before_loading_any_upstream_code(tmp_path, monkeypatch):
    vocab = tmp_path / "tokenizer.json"
    vocab.write_bytes(b"untrusted")
    monkeypatch.setattr(
        study.window.controls.queries, "_templates", lambda *_: pytest.fail("unexpected upstream load")
    )
    with pytest.raises(ValueError):
        study.reproduce(None, None, None, tokenizer=vocab)
