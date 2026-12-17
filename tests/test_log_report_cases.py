"""Independent checks of the hand-written counterexamples. No model or log selector."""

import json
from collections import Counter
from copy import deepcopy

from experiments.log_sample.report_cases import cases
from triage import log_preview, retained_requests, trajectory, visible_claims


def test_frozen_matrix_and_independent_mutable_inputs():
    bank = cases()
    assert isinstance(bank, tuple) and len({c.key for c in bank}) == len(bank) == 100
    assert Counter(c.expected for c in bank) == {True: 37, False: 43, None: 20}
    assert bank == cases()
    for i in range(0, len(bank), 5):
        group = bank[i : i + 5]
        assert len({c.key.split(".")[0] for c in group}) == 1
        assert all(c.raw["messages"][:-1] == group[0].raw["messages"][:-1] for c in group)
        assert all(c.raw["tool_calls"] == group[0].raw["tool_calls"] for c in group)
        assert group[-2].expected is False and group[-1].expected is None
    bank[0].raw["tool_calls"][0]["result"]["params"]["namespace"] = "changed"
    assert bank[1:] == cases()[1:]
    assert bank[0] != cases()[0]


def test_paired_worlds_change_only_the_hidden_rows():
    bank = cases()
    for offset in range(0, len(bank), 10):
        for j in range(5):
            left, right = bank[offset + j], bank[offset + j + 5]
            assert left.raw["result"] == right.raw["result"]
            assert left.raw["messages"][::2] == right.raw["messages"][::2]
            assert left.raw["tool_calls"] != right.raw["tool_calls"]
            for a, b in zip(left.raw["tool_calls"], right.raw["tool_calls"], strict=True):
                assert a["tool_call_id"] == b["tool_call_id"]
                assert a["result"]["params"] == b["result"]["params"]
                page_a, footer_a = log_preview.split_output(a["result"]["data"])
                page_b, footer_b = log_preview.split_output(b["result"]["data"])
                assert footer_a == footer_b and footer_a
                assert page_a.splitlines()[-10:] == page_b.splitlines()[-10:]


def _observed(raw, rows, requests, target, claim):
    # Audit the frozen answer against independently checked raw occurrences.
    # A single occurrence in another page cannot complete an error pair.
    facts = []
    for item in requests:
        call = rows[item.page]["call"]
        pod = raw["tool_calls"][call - 1]["result"]["params"]["pod_name"]
        if target not in ("frontend", "pod/" + pod):
            continue
        for done in item.done:
            if claim == "paired_errors":
                for error in item.error:
                    facts.append((call, tuple(sorted((done + 1, error + 1)))))
            elif (claim == "http_500" and item.status == 500) or (claim == "http_5xx" and item.status >= 500):
                facts.append((call, (done + 1,)))
    return tuple(sorted(facts))


def test_every_original_coordinate_and_report_is_verifiable():
    for case in cases():
        raw = case.raw
        saved = deepcopy(raw)
        trace = trajectory.review(raw)
        assert trace["state"] in ("review", "no_flags") and trace["turns"] == 3, case.key
        report = trajectory.parse_report(raw)
        assert report == json.loads(raw["messages"][-1]["content"])
        assert len(report["not_causes"]) == 2 and report["unexplained"]
        target = report["not_causes"][0]
        claim = case.key.split(".")[1]
        span = visible_claims.denial(target["why"])
        if claim in ("cause", "unsupported"):
            assert span is None and case.expected is (None if claim == "unsupported" else False)
        else:
            assert span["measure"] == claim and case.expected is bool(case.witness)
        rows, bodies, requests = retained_requests.inspect(raw)
        assert len(bodies) == len(rows) == 2
        assert [row["visible_from"] for row in rows] == [2, 3]
        assert all(row["shown"] == row["available"] == 40 for row in rows)
        observed = _observed(raw, rows, requests, target["object"], claim)
        assert case.witness == observed, case.key
        assert raw == saved


def test_early_near_split_and_alternate_proofs_are_distinct():
    bank = {c.key.split(".")[0]: c for c in cases() if c.key.endswith(".paired_errors")}
    assert bank["early"].witness == ((1, (1, 2)),)
    assert bank["near"].witness == ((1, (28, 29)),)
    assert bank["joined"].witness == ((2, (4, 7)),)
    assert not bank["split"].witness and not bank["mixed_conflict"].witness
    assert bank["straddle"].witness == ((1, (1, 31)),)
    assert bank["visible"].witness == ((1, (36, 37)),)
    assert len(bank["duplicates"].witness) == 4
    case = bank["alternate"]
    lines = case.raw["tool_calls"][0]["result"]["data"].splitlines()
    assert case.witness == ((1, (1, 2)), (1, (6, 7)))
    assert len(lines[0].encode("utf8")) > 4096
    assert len(f"[p1 l6] {lines[5]}\n[p1 l7] {lines[6]}".encode()) <= 4096
