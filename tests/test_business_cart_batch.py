"""Use only synthetic log rows and a local formatter. Never start Holmes or a Go fixture."""

import json
from collections import Counter
from copy import deepcopy

import pytest
from test_business_cart_verbose import _stub
from test_cart_filter import lines
from test_cart_mix import _render

from experiments.business import cart_batch as batch
from triage import tool_evidence


def test_visible_targets_limit_queries_and_account_for_missing_and_deferred_separately(monkeypatch):
    _stub(monkeypatch)
    before = lines()
    original = deepcopy(before)
    report = batch.experiment(None, original, len)
    assert before == original
    assert report["orders"] == ["serial", "interleaved"] and report["extra"] == [0, 1, 16, 51, 55, 64]
    summaries = report["summary"]
    assert set(summaries) == {"3", "4", "5", "60"}
    assert sum(s["same_initial_response"] for s in summaries.values()) == 228
    assert sum(s["rendered_followups"] for s in summaries.values()) == 684
    for key, meta in summaries.items():
        cap = int(key)
        targets = min(4, cap)
        assert meta["visible_targets"] == targets
        assert meta["single_group_available"] is (cap == 60)
        assert meta["same_initial_response"] == 12 * (1 + targets)
        for condition in ("intact", "one_missing"):
            missing = condition == "one_missing"
            trials = 12 * (targets if missing else 1)
            assert len(meta[condition]) == 5
            for budget, point in enumerate(meta[condition]):
                lookups = min(budget, 1 if cap == 60 else targets)
                visited = targets if cap == 60 and budget else lookups
                unpaired = 12 * visited if missing else 0
                assert point["budget"] == budget and point["trials"] == trials
                assert point["targets"] == trials * targets
                assert point["lookups"] == trials * lookups
                assert point["rows"] == trials * visited * 3 - unpaired
                assert point["recovered"] == trials * visited - unpaired
                assert point["pending"] == trials * (targets - visited)
                assert point["unresolved"] == unpaired
                assert point["total"] == point["args"] + point["reply"]
                assert point["min_tokens"] * trials <= point["total"] <= point["max_tokens"] * trials
                assert (point["total"] == 0) is (budget == 0)
    public = json.dumps(report)
    for secret in ("http.req", "viewer", "request started", "example-", "cart diagnostic", "frontend-"):
        assert secret not in public


def test_plans_see_only_first_response_and_link_gets_exact_consumed_prefix(monkeypatch):
    _stub(monkeypatch)
    monkeypatch.setattr(batch, "_COUNTS", (0, 64))
    preview, link = batch.cart_batches.preview, batch.cart_batches.link
    frozen, pages, prefixes = {}, Counter(), Counter()

    def plan(history, issued, *, budget):
        assert issued == 1 and len(history) == 2
        params = json.loads(history[0]["tool_calls"][0]["function"]["arguments"])
        assert params["filter"] == batch.f._STATUS
        assert "request error" not in history[1]["content"]
        assert "cart diagnostic" not in history[1]["content"]
        cap = params["limit"]
        assert pages[cap] == 0 and (cap, budget) not in frozen
        frozen[cap, budget] = deepcopy(history)
        return preview(history, issued, budget=budget)

    def render(api, original, order, args, eligible):
        cap = args["limit"]
        if args["filter"] != batch.f._STATUS:
            assert all((cap, n) in frozen for n in range(5))
            pages[cap] += 1
        return _render(api, original, order, args, eligible)

    def verify(history, issued, extra, *, budget):
        original = json.loads(history[0]["tool_calls"][0]["function"]["arguments"])
        cap = original["limit"]
        assert history == frozen[cap, budget]
        expected = min(budget, 1 if cap == 60 else min(4, cap))
        assert len(extra) == 2 * expected
        ids = {history[1]["tool_call_id"]}
        for index in range(expected):
            request, reply = extra[index * 2 : index * 2 + 2]
            (tool,) = request["tool_calls"]
            assert tool["id"] == reply["tool_call_id"] and tool["id"] not in ids
            ids.add(tool["id"])
            args = json.loads(tool["function"]["arguments"])
            assert args == {**original, "filter": args["filter"]}
        prefixes[cap, budget] += 1
        return link(history, issued, extra, budget=budget)

    monkeypatch.setattr(batch.cart_batches, "preview", plan)
    monkeypatch.setattr(batch.cart_batches, "link", verify)
    monkeypatch.setattr(batch.f, "_render_checked", render)
    report = batch.experiment(None, lines(), len)
    assert len(frozen) == 20
    for cap, summary in report["summary"].items():
        assert pages[int(cap)] == summary["rendered_followups"]
        assert all(prefixes[int(cap), b] == summary["same_initial_response"] for b in range(5))


def test_accounting_counts_real_serialized_call_ids_and_only_when_issued(monkeypatch):
    _stub(monkeypatch)
    monkeypatch.setattr(batch, "_COUNTS", (64,))
    monkeypatch.setattr(batch, "_LIMITS", (4,))
    charges = {"second": 2, "third": 3, "fourth": 5, "fifth": 7}

    def meter(text):
        if text.startswith(tool_evidence._ECHO):
            _, metadata, body = tool_evidence._parts(text)
            assert "LOG QUERY METADATA" in body
            return charges[metadata["tool_call_id"]]
        assert json.loads(text)["limit"] == 4
        return 11

    panel = batch.experiment(None, lines(), meter)["summary"]["4"]
    for condition in ("intact", "one_missing"):
        for budget, item in enumerate(panel[condition]):
            expected = sum(list(charges.values())[:budget])
            assert item["reply"] == item["trials"] * expected
            assert item["args"] == item["trials"] * budget * 11
            assert item["min_tokens"] == item["max_tokens"] == expected + budget * 11


@pytest.mark.parametrize(
    "field", ["limit", "start_time", "end_time", "pod_name", "namespace", "exclude_filter"]
)
def test_modified_scope_or_raised_cap_fails_before_any_followup(monkeypatch, field):
    _stub(monkeypatch)
    preview = batch.cart_batches.preview

    def changed(*args, **kwargs):
        draft = preview(*args, **kwargs)
        if draft.batches:
            draft.batches[0].params[field] = 60 if field == "limit" else "different"
        return draft

    def only_first(api, original, order, args, eligible):
        assert args["filter"] == batch.f._STATUS
        return _render(api, original, order, args, eligible)

    monkeypatch.setattr(batch.cart_batches, "preview", changed)
    monkeypatch.setattr(batch.f, "_render_checked", only_first)
    with pytest.raises(ValueError):
        batch.experiment(None, lines(), len)


@pytest.mark.parametrize(
    "field", ["issued", "turn", "visible_from", "error_line", "completion_line", "rpc", "code"]
)
def test_later_citations_must_be_checked_against_their_actual_source_page(monkeypatch, field):
    _stub(monkeypatch)
    link = batch.cart_batches.link

    def changed(*args, **kwargs):
        view = link(*args, **kwargs)
        if len(view["recovered"]) > 1:
            ref = view["recovered"][-1]["later"]
            ref[field] = "unknown" if field in ("rpc", "code") else ref[field] - 1
        return view

    monkeypatch.setattr(batch.cart_batches, "link", changed)
    with pytest.raises(ValueError):
        batch.experiment(None, lines(), len)


@pytest.mark.parametrize("damage", ["pending", "unresolved", "source_position", "early_signal"])
def test_dropped_controls_or_a_changed_initial_response_are_detected(monkeypatch, damage):
    _stub(monkeypatch)
    link = batch.cart_batches.link

    def changed(*args, **kwargs):
        view = link(*args, **kwargs)
        if damage == "pending" and view["pending"]:
            view["unresolved"].append(view["pending"].pop())
        if damage == "unresolved" and view["unresolved"]:
            view["pending"].append(view["unresolved"].pop())
        return view

    def render(api, original, order, args, eligible):
        params, text, shown = _render(api, original, order, args, eligible)
        if damage == "source_position" and args["filter"] != batch.f._STATUS:
            shown = list(reversed(shown))
        if damage == "early_signal" and args["filter"] == batch.f._STATUS and "background" in original[6]:
            text = text.replace("2026-01-01T00:00:00Z", "2026-01-01T00:00:01Z")
        return params, text, shown

    monkeypatch.setattr(batch.cart_batches, "link", changed)
    monkeypatch.setattr(batch.f, "_render_checked", render)
    with pytest.raises(ValueError):
        batch.experiment(None, lines(), len)
