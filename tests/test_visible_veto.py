"""A disqualified frontend page cannot conceal a contradictory business completion."""

from copy import deepcopy
from itertools import product

import pytest
from test_log_request_replay import CODE, investigation, pair

from experiments.log_sample.claim_replay import substitute
from triage import log_coverage, log_guide, trajectory, visible_failures, wording

CLAIMS = ("日志无错误", "日志无 HTTP 500", "日志无 HTTP 5xx")
VARIANTS = tuple(product(CLAIMS, ("container", "pod", "namespace"), (False, True), (False, True)))


def example(claim, scope, reverse, damaged, relation):
    err, done = pair()
    other = pair("unrelated", **{scope: "wrong"})[1]
    target = {"conflict": {**done, CODE: 200}, "same": done, "different": pair("another")[1]}[relation]
    pages = [[err, done, *(["text"] * 10)], [target, other]]
    raw = substitute(investigation(*(pages[::-1] if reverse else pages)), claim)
    if damaged:
        raw["tool_calls"][0 if reverse else 1]["result"]["data"] += "changed"
    return raw


def inspect(raw):
    trace = trajectory.review(raw)
    assert trace["state"] in ("review", "no_flags")
    coverage = log_coverage.inspect(raw, trace)
    plan = wording.plan(raw, trace, None, coverage, None)
    preview = wording.preview(raw, plan) if plan else None
    return (
        any(f["code"] == "visible_log_conflict" for f in trace["findings"]),
        any("counterexample" in item for item in (coverage or {}).get("items", [])),
        bool(preview and preview["fields"]),
        any(item["kind"] == "pair" for item in log_guide.inspect(raw)["entries"]),
        any(
            v.error_line
            for *_, facts in visible_failures._observed_pages(raw, trace, require_archive=True)
            for v in facts
        ),
    )


@pytest.mark.parametrize("variant", VARIANTS)
@pytest.mark.parametrize("relation", ["conflict", "same", "different"])
def test_only_the_conflicting_request_should_be_vetoed(variant, relation):
    raw = example(*variant, relation)
    before = deepcopy(raw)
    assert inspect(raw) == (relation != "conflict",) * 5
    assert raw == before


def test_disqualified_page_can_never_supply_a_positive_pair_or_its_missing_half():
    err, done = pair()
    other = pair("unrelated", container="wrong")[1]
    for groups in [([err, done, other],), ([err], [done, other]), ([done], [err, other])]:
        raw = substitute(investigation(*groups), "日志无错误")
        trace = trajectory.review(raw)
        assert not any(f["code"] == "visible_log_conflict" for f in trace["findings"])
        assert not any(v["paired_errors"] for v in visible_failures.inspect(raw, trace))
