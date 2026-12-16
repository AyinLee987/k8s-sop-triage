"""Only verified, visible cart failures can trigger an include/exclude warning."""

import json
from copy import deepcopy

import pytest
from test_cart_exclusion_retry import sample
from test_cart_reply_guards import _page, _raw
from test_cart_rpc_rejection import _pair
from test_log_funnel import POD, page
from test_visible_failures import CODE, REQ

from triage import cart_gap_coach as coach

STATUS = '"http.resp.status":500'
PATH = '"http.req.path":"/cart"'
COMPLETE = "request complete"
VERB = '"http.req.method":"GET",'


def filtered(*rows, include=STATUS):
    n = len(rows)
    args, text = page(
        total=n + 10,
        matched=n + 2,
        excluded=0,
        available=n + 2,
        include=include,
        exclude=None,
        limit=n,
        window=False,
    )
    footer = text.split("\n", n)[-1]
    lines = [json.dumps(r, sort_keys=True, separators=(",", ":")) for r in rows]
    return args, "\n".join([*lines, footer])


def prefix(*pages):
    return _raw(*pages)["messages"][:-1]


def together(*pages):
    messages = prefix(*pages)
    requests = [m["tool_calls"][0] for m in messages[::2]]
    return [{"role": "assistant", "tool_calls": requests}, *messages[1::2]]


@pytest.mark.parametrize(
    "pattern",
    [
        STATUS,
        PATH + ".*" + COMPLETE,
        VERB + PATH + ".*" + STATUS,
        STATUS + ".*" + COMPLETE,
        STATUS.replace(".", r"\."),
        COMPLETE.upper(),
    ],
)
def test_static_condition_and_positive_witness(pattern):
    _, d = _pair()
    history = prefix(filtered(d, include=pattern))
    before = deepcopy(history)
    note = coach.advise(history)
    assert history == before
    assert note["sources"] == [{"issued": 1, "reason": "completion", "shown": 1, "available": 3}]
    assert note["requests"] == [[{"issued": 1, "turn": 1, "visible_from": 2, "completion_line": 1}]]
    assert "调高上限" in coach.describe(note)
    out = json.dumps(note) + coach.describe(note)
    assert all(s not in out for s in (pattern, POD, "private", "request error", "tool_call_id", "GetQuote"))


def test_two_concurrent_results_one_prompt_one_reference_per_page_per_request():
    _, d = _pair()
    rows = [{**d, REQ: f"example-{i}"} for i in range(3)]
    x, y, z = together(filtered(*rows), filtered(*rows, include=STATUS + ".*" + COMPLETE))
    note = coach.advise([x, z, y])
    assert coach.advise([x, y, z]) == note
    assert len(note["requests"]) == 3 and len(note["sources"]) == 2
    for i, refs in enumerate(note["requests"], 1):
        assert [(r["issued"], r["completion_line"]) for r in refs] == [(1, i), (2, i)]
    assert coach.describe(note).count("可能漏掉") == 1
    assert coach.advise([x, y, z, {"role": "assistant", "content": "next"}]) is None
    assert coach.advise([x, y, z, y]) is None


def test_ping_uses_the_separate_exclusion_check():
    note = coach.advise(prefix(sample()))
    assert note["sources"][0]["reason"] == "ping"
    assert "shipping" in coach.describe(note) and "调高上限" not in coach.describe(note)
    assert coach.advise(prefix(sample(closed=False))) is None


@pytest.mark.parametrize(
    "pattern",
    [
        ".*",
        STATUS + "|error",
        STATUS + ".*",
        STATUS + "..*",
        STATUS + r"\.*" + COMPLETE,
        "(.*)",
        r"\w+",
        PATH,
        STATUS + " .*",
        STATUS + ".*" + STATUS,
        "error",
        "错误",
    ],
)
def test_unrecognized_and_mixed_filters_cannot_trigger_a_completion_warning(pattern):
    assert not coach.advise(prefix(filtered(_pair()[1], include=pattern)))


def test_a_visible_error_on_any_verified_page_suppresses_only_the_matching_id():
    e, d = _pair()
    other = {**d, REQ: "unrelated"}
    for evidence in (_page(e), _page(d, e), _page({**e, "error": "unknown"}, d), _page(e, d)):
        current = prefix(evidence, filtered(d, other))
        assert not coach.advise(current[:2])
        (refs,) = coach.advise(current)["requests"]
        assert refs[0]["completion_line"] == 2 and refs[0]["issued"] == 2
        assert not coach.advise(together(evidence, filtered(d)))


def test_conflicting_rows_bad_query_or_boundary_prevent_an_intervention():
    _, d = _pair()
    assert not coach.advise(prefix(filtered(d, {**d, REQ: "ok", CODE: 200})))
    assert not coach.advise(prefix(_page({**d, CODE: 200}), filtered(d)))
    request, response = prefix(filtered(d))
    assert not coach.advise([request, {**response, "return_code": 1}])
    assert not coach.advise([request, {**response, "name": "other"}])
    assert not coach.advise([request, {**response, "data": "other"}])
    assert not coach.advise(
        [request, {**response, "content": response["content"].replace("Showing latest 1", "Showing latest 4")}]
    )
    assert not coach.advise([request])
