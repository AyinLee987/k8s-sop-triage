"""Check raw synthetic coordinates and hand-set contexts independently of the readers."""

import json
from collections import Counter
from itertools import product

import pytest

from experiments.log_sample.conflict_cases import pairs
from triage import log_bundle, retained_requests


@pytest.fixture(scope="module")
def bank():
    return pairs()


def test_complete_matrix_and_fresh_records(bank):
    donors = ("ordinary", "slow", "checkout", "multiple", "single")
    contexts = ("same", "pod", "path", "time", "session")
    keys = {
        f"{d}.{c}.{i}.{a}" for d, c, i, a in product(donors, contexts, (4, 9, 10, 27), ("forward", "reverse"))
    }
    assert isinstance(bank, tuple) and len(bank) == len(keys) == 200
    assert {p.key for p in bank} == keys
    assert Counter(p.same for p in bank) == {True: 40, False: 160}
    other = pairs()
    assert bank == other
    other[0].control["tool_calls"][0]["result"]["params"]["namespace"] = "changed"
    assert other[0].control != bank[0].control and other[0].conflict == bank[0].conflict
    assert other[1:] == bank[1:]


def _page(raw, page, reverse):
    call = raw["tool_calls"][1 - page if reverse else page]
    reply = raw["messages"][2 * page + 1]
    assert call["tool_call_id"] == reply["tool_call_id"] == f"call-{page + 1}"
    data = call["result"]["data"]
    assert reply["content"].endswith(data)
    lines = data.splitlines()
    return call["result"]["params"]["pod_name"], [json.loads(s) for s in lines[:40]]


def test_only_one_hidden_line_changes_and_labels_match_original_coordinates(bank):
    differences = {
        "same": set(),
        "pod": {"pod"},
        "path": {"http.req.path"},
        "session": {"session"},
        "time": {"timestamp"},
    }
    for p in bank:
        donor, context, line, order = p.key.split(".")
        assert (p.donor, p.line, p.reverse) == (donor, int(line), order == "reverse")
        a, b = p.control, p.conflict
        assert a["result"] == b["result"] and a["messages"][:3] == b["messages"][:3]
        assert a["messages"][4:] == b["messages"][4:]
        assert a["tool_calls"][int(p.reverse)] == b["tool_calls"][int(p.reverse)]
        for raw in (a, b):
            assert json.loads(raw["result"])["not_causes"][0]["why"] == "日志无错误"
        anchor_pod, first = _page(a, 0, p.reverse)
        _, left = _page(a, 1, p.reverse)
        pod, right = _page(b, 1, p.reverse)
        assert [i for i, (x, y) in enumerate(zip(left, right, strict=True), 1) if x != y] == [p.line]
        assert left[p.line - 1] == right[0]
        error, done = first[35:37]
        challenge = right[p.line - 1]
        assert error["message"] == "request error"
        assert done["message"] == challenge["message"] == "request complete"
        assert done["http.resp.status"] == 500 and challenge["http.resp.status"] == 200
        assert error["http.req.id"] == done["http.req.id"] == challenge["http.req.id"] == "qA000"
        assert done.keys() == challenge.keys()
        delta = {k for k in done if done[k] != challenge[k]} - {"http.resp.status"}
        if pod != anchor_pod:
            delta.add("pod")
        assert delta == differences[context] and p.same is (not delta)


def test_exact_donor_copies_and_protected_context(bank):
    for p in bank:
        _, rows = _page(p.conflict, 1, p.reverse)
        main = rows[0]
        assert main["http.req.id"] == "qD000" and main["http.resp.status"] == 200
        assert (main["http.resp.took_ms"] == 512) == (p.donor == "slow")
        assert (main["http.req.path"] == "/cart/checkout") == (p.donor == "checkout")
        assert [i for i, row in enumerate(rows, 1) if row == main] == ([1] if p.donor == "single" else [1, 30])
        if p.donor == "multiple":
            assert rows[1] == rows[27] and rows[1]["http.resp.took_ms"] == 610
            assert rows[2] == rows[28] and rows[2]["http.req.path"] == "/cart/checkout"
            assert len({s["http.req.id"] for s in rows[:3]}) == 3


def _baseline(raw):
    rows, bodies, requests = retained_requests.inspect(raw)
    source = log_bundle.prepare(bodies, requests, 10, cap=4096)
    excerpt = log_bundle.choose(source, scope="all", schedule="sparse")
    displayed = tuple((k, source.lines[k[0]][k[1]]) for k in sorted(source.first))
    headers = tuple((row["call"], raw["tool_calls"][row["call"] - 1]["result"]["params"]) for row in rows)
    return headers, displayed, excerpt.extract(bodies), excerpt.indexes


def test_frozen_baseline_cannot_distinguish_paired_inputs(bank):
    # Selectors are used here only after the entire bank and labels exist.
    for p in bank:
        left = _baseline(p.control)
        right = _baseline(p.conflict)
        assert left == right, p.key
        assert (1, p.line - 1) not in right[-1]
        assert (1, 0) in right[-1]
