"""Synthetic payment windows and anonymous review coordinates only."""

import json
from copy import deepcopy

import pytest
from test_currency_timing import EPOCH_MS
from test_decision_preview_observer import _walk
from test_decision_previews import _check, _run
from test_decision_series import _pending
from test_log_coverage import BAR, page
from test_log_funnel import POD, STAMP
from test_log_funnel import page as formatted
from test_log_stages import record
from test_series_edit import ROW, root
from test_service_log_followup import _PAY, _server

from triage import series_followup as follow

_START = "2027-02-03T03:06:00Z"
_END = "2027-02-03T03:10:00Z"
_RANGE = ROW.replace("12:22–12:26", "03:06–03:09")
_USER = {"role": "user", "content": "private"}


def _answer(**changes):
    return _pending(root(**{"evidence": [_RANGE], **changes}))


def _page(*entries, **opts):
    rows = [json.dumps(e) for e in entries]
    args, _ = page(*rows, **opts)
    shown = len(rows)
    available = shown + opts.get("omitted", 0)
    _, example = formatted(
        total=available,
        matched=available,
        available=available,
        excluded=0,
        limit=shown,
        include=args.get("filter"),
        exclude=args.get("exclude_filter"),
    )
    footer = (
        example.split("\n", shown)[-1].replace(POD, args["pod_name"]).replace(STAMP, "2027-02-03T03:12:00Z")
    )
    footer = footer.replace(
        "-60 (UTC) to now (UTC)\n  Started: 1 minute before end time",
        f"{args['start_time']} (UTC) to {args['end_time']} (UTC)",
    )
    return args, "\n".join([*rows, footer])


def _payment(*extra, change=None, **options):
    params = {
        "pod_name": _PAY,
        "start_time": "2027-02-03T03:04:00Z",
        "end_time": "2027-02-03T03:05:00Z",
        "limit": 80,
        "filter": None,
        "exclude_filter": None,
        **options,
    }
    entry = {**_server(_PAY), "hostname": params["pod_name"], "time": EPOCH_MS + 110, **(change or {})}
    return _page(entry, *extra, **params)


def _checkout(*, paid=True, **options):
    params = {
        "pod_name": "checkoutservice-private-pod",
        "start_time": _START,
        "end_time": _END,
        "limit": 2,
        "filter": "PlaceOrder|payment",
        "exclude_filter": None,
        "omitted": 2,
        **options,
    }
    row = {"timestamp": "2027-02-03T03:06:15Z", "severity": "info", "message": '[PlaceOrder] user_id="private"'}
    result = {**row, "timestamp": "2027-02-03T03:06:16Z", "message": "payment went through (private)"}
    return _page(row, result if paid else row, **params)


def _history(*pages):
    raw = record(*(pages or (_payment(), _checkout())))
    return [deepcopy(_USER), *raw["messages"][:-1]]


def test_draft_only_replaces_times_without_copying_checkout_filter_or_mutating_input():
    h = _history(_payment(), _payment(limit=50), _checkout())
    pending = _answer()
    before = deepcopy((h, pending))
    draft = follow.preview(h, pending)
    assert draft and draft.params == {**_payment()[0], "start_time": _START, "end_time": _END}
    assert (h, pending) == before
    assert draft.summary["checkout_omitted"] == 2 and draft.summary["seconds"] == 240
    assert draft.summary["template"] == {"issued": 1, "returned": 1, "visible_from": 2}
    assert draft.summary["anchor"] == {"issued": 3, "returned": 3, "visible_from": 4}
    assert draft.summary["payments"][0]["before_ns"] == 60_000_000_000
    assert all(s not in repr(draft) for s in ("private", "2027-", "03:06", "PlaceOrder", "user_id", "pod_name"))
    draft.params.clear()
    assert (h, pending) == before


def test_reverse_arrivals_use_request_coordinates_and_visibility_not_archive_positions():
    user, a, r1, b, r2 = _history()
    a["tool_calls"].extend(b["tool_calls"])
    note = follow.preview([user, a, r2, r1], _answer()).summary
    assert note["template"] == {"issued": 1, "returned": 2, "visible_from": 2}
    assert note["anchor"] == {"issued": 2, "returned": 1, "visible_from": 2}
    assert note["turn"] == 2


@pytest.mark.parametrize("end", [_START, "2027-02-03T03:06:01Z", _END])
def test_do_not_infer_a_gap_when_a_payment_window_already_touches_or_overlaps(end):
    assert not follow.preview(_history(_payment(), _checkout(), _payment(end_time=end)), _answer())


@pytest.mark.parametrize(
    "pages",
    [
        [_payment()],
        [_checkout()],
        [_payment(), _checkout(), _checkout()],
        [_payment(), _checkout(), _payment(pod_name="paymentservice-private-2")],
        [_payment(), _checkout(paid=False)],
        [_payment(), _checkout(end_time="2027-02-03T03:11:00Z")],
        [_payment(change={"pid": False}), _checkout()],
        [_payment(change={"hostname": "private-host"}), _checkout()],
        [_payment(change={"time": EPOCH_MS - 6000}), _checkout()],
        [_payment({**_server(_PAY), "time": EPOCH_MS + 55000}), _checkout()],
        [_payment(limit=201), _checkout()],
        [_payment(filter="Charge"), _checkout()],
        [_payment(exclude_filter="null"), _checkout()],
        [_payment(namespace="private"), _checkout()],
        [_payment(unknown="private"), _checkout()],
    ],
)
def test_withhold_on_unsupported_or_conflicting_source(pages):
    assert not follow.preview(_history(*pages), _answer())


@pytest.mark.parametrize(
    "old,new",
    [
        ("- Log source:", "- Other:"),
        ("- Query executed at:", "- Other:"),
        ("- Log time range:", "- Other:"),
        ("03:05:00Z (UTC)", "03:05:01Z (UTC)"),
        ("- Pod:", "- Pod: wrong\n- Pod:"),
        ("- Namespace:", "- Namespace: boutique\n- Namespace:"),
        ("Total logs found", "Include filter: hidden\nTotal logs found"),
        ("Display:", BAR + "\nBad:"),
        ("PaymentService#Charge", "unknown"),
    ],
)
def test_do_not_accept_an_unverified_or_misidentified_template(old, new):
    h = _history()
    assert old in h[2]["content"]
    h[2]["content"] = h[2]["content"].replace(old, new)
    assert not follow.preview(h, _answer())


@pytest.mark.parametrize("role", ["system", "developer", "user"])
def test_reject_context_changes_between_queries(role):
    h = _history()
    h.insert(3, {"role": role, "content": "new private context"})
    assert not follow.preview(h, _answer())


def test_withhold_on_missing_reply_error_unsigned_context_or_multiple_lists():
    h = _history()
    assert not follow.preview(h[:-1], _answer())
    assert not follow.preview(h, _pending(root(evidence=[_RANGE]), root(evidence=[_RANGE])))
    assert not follow.preview(h, {**_answer(), "signature": "private"})
    assert not follow.preview(h, _answer(evidence=[ROW]))
    assert not follow.preview(h, _answer(object="boutique/Deployment/cartservice"))
    assert not follow.preview([deepcopy(_USER), *h], _answer())
    h[2]["status"] = "error"
    assert not follow.preview(h, _answer())


@pytest.mark.parametrize("exact", [False, True])
def test_draft_is_independent_of_reported_median_and_only_opt_in(exact):
    rows = [*_history(), _answer(explains="实测中位 173ms" if exact else "实测中位 157ms")]
    assert "payment_check" not in _check(rows)
    note = _check(rows, evidence=True)
    assert ("sample_check" in note) is not exact
    assert note["payment_check"] == follow.preview(rows[:-1], rows[-1]).summary
    actor, _ = _walk(rows, "fields", evidence=True)
    assert actor.payment_check == note["payment_check"]
    actor.inspect_choices(None)
    assert actor.payment_check is None


def test_cli_keeps_window_distinct_from_answer_edits_and_never_displays_parameters():
    data = json.dumps([*_history(), _answer()]).encode()
    out = _run(data, "--evidence", "--json")
    assert out.returncode == 0 and not out.stderr
    report = json.loads(out.stdout)
    assert report["selected"] == 0 and len(report["payment_checks"]) == 1
    assert report["payment_checks"][0]["limit"] == 80
    page = _run(data, "--evidence")
    assert page.returncode == 0 and not page.stderr
    text = page.stdout.decode()
    assert "草稿未执行" in text and "提早 60 秒结束" in text and "发出 #2、返回 #2" in text
    for value in ("private", "PlaceOrder", "2027-", "pod_name", "03:06"):
        assert value not in text and value not in out.stdout.decode()
    assert b"payment_checks" not in _run(data, "--json").stdout


@pytest.mark.parametrize("service", ["payment", "checkout"])
def test_withhold_if_the_logged_display_is_shorter_than_the_available_budget(service):
    good = _history(_payment(omitted=1, limit=1), _checkout())
    assert follow.preview(good, _answer())
    prior = _payment(omitted=1) if service == "payment" else _payment()
    anchor = _checkout(limit=40) if service == "checkout" else _checkout()
    assert not follow.preview(_history(prior, anchor), _answer())


@pytest.mark.parametrize(
    "before,after",
    [
        ("Include filter: 'PlaceOrder|payment'", "Include filter: 'wrong'"),
        ("Matched: 4 logs", "Matched: 1 logs"),
        ("100.0% of total", "50.0% of total"),
        ("Filtering Applied:", "Other:"),
        ("Hit display limit!", "Hidden rows!"),
        ("  1. Include filter:", "  2. Include filter:"),
    ],
)
def test_withhold_on_a_contradictory_checkout_footer(before, after):
    rows = _history()
    assert follow.preview(rows, _answer()) and before in rows[-1]["content"]
    rows[-1]["content"] = rows[-1]["content"].replace(before, after)
    assert not follow.preview(rows, _answer())


@pytest.mark.parametrize("pod", ["paymentservice-cartservice-private", "paymentservice-checkoutservice"])
def test_reject_two_service_labels_in_one_pod_name(pod):
    assert not follow.preview(_history(_payment(pod_name=pod), _checkout()), _answer())
