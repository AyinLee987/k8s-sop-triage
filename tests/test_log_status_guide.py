"""Completion-only navigation on synthetic frontend pages. No archived investigations."""

import json
from copy import deepcopy

import pytest
from test_log_funnel import POD
from test_log_request_replay import investigation
from test_visible_failures import CODE, pair

from triage import log_assertions, log_guide

_EXACT = "日志中没有 HTTP 500"
_FAMILY = "日志没有 HTTP 5xx"
_OTHER = "日志无报错"
_TAIL = ["tail"] * 10


def _failure(code=500, size=4097):
    """Specify the raw error row in UTF-8 bytes independently of the citation overhead."""
    err, done = pair(**{CODE: code})
    err["error"] = "错"
    err["error"] += "X" * (size - len(json.dumps(err, ensure_ascii=False).encode("utf8")))
    line = json.dumps(err, ensure_ascii=False)
    assert len(line.encode("utf8")) == size and len(line) < size
    return line, done


def _record(*pages, why=_EXACT, obj="frontend", earlier=(), reverse=False):
    raw = investigation(*pages)
    report = {"root_causes": [], "not_causes": [*earlier, {"object": obj, "why": why}]}
    raw["result"] = raw["messages"][-1]["content"] = json.dumps(report)
    if reverse:
        raw["tool_calls"].reverse()
    return raw


def _views(raw):
    before = deepcopy(raw)
    previous = log_guide.locate(raw, include_status=False)
    current = log_guide.locate(raw)
    assert before == raw
    if previous:
        note, texts = previous
        assert note["version"] == 1 and all(r["kind"] in ("pair", "line") for r in note["entries"])
        # Previously printed entry numbers keep pointing to the same rows.
        assert current[0]["entries"][: len(texts)] == note["entries"]
        assert current[1][: len(texts)] == texts
    return previous, current


def _unchanged(raw):
    old, new = _views(raw)
    assert old == new
    return old


def _status(*, call=1, visible=2, line=2, claim=1, measure="http_500"):
    return {
        "kind": "status",
        "call": call,
        "visible_from": visible,
        "first": [],
        "lines": [line],
        "claim": claim,
        "measure": measure,
    }


@pytest.mark.parametrize("why", [_EXACT, _FAMILY, _OTHER])
@pytest.mark.parametrize("code", [500, 503, 200])
@pytest.mark.parametrize("size", [4095, 4096, 4097])
@pytest.mark.parametrize("tail", [9, 10])
@pytest.mark.parametrize("reverse", [False, True])
def test_108_paired_comparisons_only_six_add_a_status_row(why, code, size, tail, reverse):
    err, done = _failure(code, size)
    raw = _record(["tiny"], [err, done, *_TAIL[:tail]], why=why, reverse=reverse)
    previous, current = _views(raw)
    call = 1 if reverse else 2
    # The short first source counts in the page reference even with a reversed archive.
    text = json.dumps(done)
    cost = len(("[p2 l2] " + text).encode("utf8"))
    expected = {"version": 1, "tail": 10, "extra": 1, "bytes": cost}
    pointer = ((text,),)
    if code == 200 and tail == 10:
        row = {"kind": "line", "call": call, "visible_from": 3, "lines": [2], "first": []}
        assert previous == ({**expected, "entries": [row]}, pointer)
    else:
        assert previous is None

    supports = {(500, _EXACT): "http_500", (500, _FAMILY): "http_5xx", (503, _FAMILY): "http_5xx"}
    measure = supports.get((code, why))
    if size == 4097 and tail == 10 and measure:
        row = _status(call=call, visible=3, measure=measure)
        assert current == ({**expected, "version": 2, "entries": [row]}, pointer)
    else:
        assert current == previous


@pytest.mark.parametrize("obj", ["frontend", "service/frontend", "boutique/pod/" + POD])
def test_original_claim_position_and_actual_completion_line_survive_reordering(obj):
    err, done = _failure("500")
    earlier = [
        {"object": "shippingservice", "why": _EXACT},
        {"object": "frontend", "why": "仅最近一分钟的日志没有 500"},
    ]
    raw = _record(
        ["short"],
        [err, "tail", done, *_TAIL],
        obj=obj,
        why="CPU 正常，日志中未见 HTTP 500；无重启。",
        earlier=earlier,
        reverse=True,
    )
    previous, (note, pointers) = _views(raw)
    assert previous is None
    assert note["entries"] == [_status(visible=3, line=3, claim=3)]
    assert pointers == ((json.dumps(done),),)
    rendered = log_guide.markdown(note)
    assert "排除项 3" in rendered and "仅 HTTP 500 完成行" in rendered
    assert "不能证明" in rendered and "配对" in rendered and "故障原因" in rendered
    public = rendered + json.dumps(note)
    for secret in (POD, "synthetic-id", "private-browser", "http.req.", "request complete", "XXX"):
        assert secret not in public


@pytest.mark.parametrize(
    "why",
    [
        "监控摘要中 HTTP 5xx 为零",
        "日志中没有 HTTP 503",
        "只看了前两行，日志中没有 HTTP 500",
        "日志没有持续五分钟返回 500",
        "上一班说日志中没有 HTTP 500",
        "请核实“日志没有 HTTP 500”",
        "日志中没有 HTTP 500？",
        "日志中没有 HTTP 500，但下单时有异常",
        "日志无 500，日志无 5xx",
        "日志中没有 HTTP 500 的根因",
        "日志没有 ERROR",
    ],
)
def test_no_inference_from_qualified_quoted_ambiguous_or_nonstatus_text(why):
    assert _unchanged(_record([*_failure(), *_TAIL], why=why)) is None


def test_assertion_markers_are_not_direct_denials_even_in_their_own_mode():
    raw = _record([*_failure(), *_TAIL], why=_EXACT + " [[log:none:http_500:all_visible]]")
    raw.update(prompt_version="v4", log_assertion_mode=log_assertions.MODE)
    assert _unchanged(raw) is None


@pytest.mark.parametrize(
    "obj", ["pod/frontend-other", "frontend,shippingservice", "shippingservice", "pod/frontend"]
)
def test_only_an_explicit_matching_frontend_target_can_qualify(obj):
    assert _unchanged(_record([*_failure(), *_TAIL], obj=obj)) is None


@pytest.mark.parametrize("code", [True, 500.0, "500 ", 499, 600, "0500", "500ms", None])
def test_invalid_or_other_status_cannot_be_rescued_by_error_text(code):
    err, done = _failure(code)
    _unchanged(_record([err.replace("XXXXX", "5xx!!", 1), done, *_TAIL], why=_FAMILY))


@pytest.mark.parametrize("other", [False, True])
def test_same_request_with_a_shorter_equivalent_error_copy_is_never_split(other):
    short, done = _failure(size=4000)
    long = " " * 120 + short
    assert json.loads(short) == json.loads(long)
    # The shorter row fits by itself, though adding the completion would not.
    assert len((short + json.dumps(done)).encode("utf8")) > 4096
    pages = [[long, done, *_TAIL], [short, done, *_TAIL]] if other else [[long, short, done, *_TAIL]]
    assert _unchanged(_record(*pages)) is None


def test_only_one_status_entry_when_every_equivalent_error_copy_is_too_large():
    err, done = _failure()
    earlier = [{"object": "frontend", "why": _FAMILY}]
    raw = _record([err, " " + err, done, done, *_TAIL], earlier=earlier)
    previous, (note, pointers) = _views(raw)
    assert previous is None
    assert note["entries"] == [_status(line=3, measure="http_5xx")]
    assert pointers == ((json.dumps(done),),)


def test_an_error_already_in_the_tail_can_supply_a_full_pair_without_paying_for_it():
    err, done = _failure()
    raw = _record([err, done, *_TAIL, err])
    note, pointers = _unchanged(raw)
    assert note["entries"] == [
        {"kind": "pair", "call": 1, "visible_from": 2, "first": [13], "lines": [2, 13]}
    ]
    assert pointers == ((json.dumps(done), err),)


@pytest.mark.parametrize("same_id", [False, True])
def test_an_existing_completion_in_scope_already_answers_the_status_question(same_id):
    err, done = _failure()
    existing = done if same_id else pair("other")[1]
    assert _unchanged(_record([err, done, *_TAIL], [existing])) is None


@pytest.mark.parametrize("obj", ["frontend", "pod/" + POD, "pod/frontend-other"])
def test_another_replicas_visible_500_only_settles_the_question_within_its_scope(obj):
    err, done = _failure()
    raw = _record([err, done, *_TAIL], [pair("other")[1]], obj=obj)
    # Change every binding on the second page, not merely the returned label.
    fn = raw["messages"][2]["tool_calls"][0]["function"]
    reply = raw["messages"][3]
    saved = raw["tool_calls"][1]["result"]
    saved["params"]["pod_name"] = "frontend-other"
    for entry, key in ((fn, "arguments"), (reply, "content"), (saved, "data")):
        entry[key] = entry[key].replace(POD, "frontend-other")
    previous, current = _views(raw)
    assert previous is None
    if obj == "pod/" + POD:
        note, pointers = current
        assert note["entries"] == [_status()]
        assert pointers == ((json.dumps(done),),)
    else:
        assert current is None


@pytest.mark.parametrize("reverse", [False, True])
@pytest.mark.parametrize(
    "change", [{CODE: 200}, {CODE: 500.0}, {"session": "other"}, {"container": "sidecar"}]
)
def test_conflicts_even_on_unselected_pages_veto_the_new_status_entry(change, reverse):
    err, done = _failure()
    raw = _record([err, done, *_TAIL], [{**done, **change}], reverse=reverse)
    _unchanged(raw)


def test_cross_page_error_and_completion_are_not_an_oversized_same_page_pair():
    err, done = _failure()
    _unchanged(_record([err, *_TAIL], [done, *_TAIL]))


def test_old_pair_and_context_keep_their_slots_when_an_exact_500_is_added():
    err, done = _failure()
    other_pair = pair("other", **{CODE: 503})
    success = pair("ok", **{CODE: 200})[1]
    pages = [[err, done, *_TAIL], [*other_pair, *_TAIL], [success, *_TAIL]]
    (old, before), (new, after) = _views(_record(*pages))
    assert [row["kind"] for row in old["entries"]] == ["pair", "line"]
    assert new["entries"] == [*old["entries"], _status()]
    assert after == (*before, (json.dumps(done),))
    assert new["extra"] == old["extra"] + 1
    assert new["bytes"] == old["bytes"] + len(("\n[p1 l2] " + json.dumps(done)).encode("utf8"))
    # The same 503 already supplies a witness to a broader 5xx denial.
    _unchanged(_record(*pages, why=_FAMILY))
