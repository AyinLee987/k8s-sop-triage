"""Check recovery credit against synthetic receipts with independently controlled execution order."""

import json

import pytest
from test_cart_hint_order import _conversation, _parallel
from test_cart_hint_recovery import _archive, _changed_window, _one, _open
from test_cart_retry_evidence import _error, pair_pages
from test_visible_failures import REQ


def _time(page, stamp):
    args, body = page
    prefix = "- Query executed at: 2026-01-02T14:"
    old = next(line for line in body.splitlines() if line.startswith(prefix))
    return args, body.replace(old, prefix + stamp + "Z (UTC)")


def _change(page, kind):
    args, body = page
    if kind in ("bounds", "both"):
        for k in ["start_time", "end_time"]:
            other = args[k][:-1] + ".000Z"
            body = body.replace(args[k], other)
            args = {**args, k: other}
    if kind in ("order", "both"):
        raw = body.splitlines()[0]
        formatted = json.dumps(dict(reversed(json.loads(raw).items())), separators=(",", ":"))
        assert formatted != raw
        body = body.replace(raw, formatted, 1)
    if kind == "window":
        return _changed_window((args, body))
    if kind == "omit":
        assert args["exclude_filter"] is None
        args = {k: v for k, v in args.items() if k != "exclude_filter"}
    return args, body


def _trial(kind, baseline="hint", order="serial"):
    first, second = pair_pages()
    done = first[1].splitlines()[0]
    peer = first if baseline == "hint" else _open(done)
    if kind == "other":
        peer = _open({**json.loads(done), REQ: "another-id"})
    if kind == "error":
        peer = _open(_error())
    peer = _change(_time(peer, "03:01" if kind == "equal" else "05:00"), kind)
    if order in ("early", "prior", "simultaneous", "earlier_reply"):
        if order != "early":
            second = _time(second, "07:00")
        d = _archive(peer, first, second)
        if order == "simultaneous":
            _parallel(d, 0)
        if order == "earlier_reply":
            a, x, b, y, c, z, f = d["messages"]
            _conversation(d, a, b, y, x, c, z, f)
    elif order == "after":
        d = _archive(first, second, peer)
    else:
        d = _archive(first, peer, second)
        if order == "parallel":
            _parallel(d, 2)
        if order == "delayed":
            a, x, b, y, c, z, f = d["messages"]
            _conversation(d, a, x, b, c, y, z, f)
    return d


@pytest.mark.parametrize("mode", ["hint", "ordinary"])
@pytest.mark.parametrize("kind", ["same", "bounds", "order", "both", "window", "equal"])
def test_reformatting_never_hides_same_scope_clock_evidence(mode, kind):
    result = _one(_trial(kind, mode))
    assert len(result["hints"]) == (2 if mode == "hint" else 1)
    if kind in ("window", "equal"):
        assert result["state"] == "recovered"
        assert result["evidence"]["hint_call"] == 1
    else:
        assert result["state"] == "unverified" and "evidence" not in result


@pytest.mark.parametrize("mode", ["hint", "ordinary"])
@pytest.mark.parametrize(
    "order", ["early", "prior", "simultaneous", "earlier_reply", "after", "parallel", "delayed"]
)
def test_only_prior_visible_serial_inversions_block_credit(mode, order):
    data = _trial("order", mode, order)
    row = _one(data)
    # "prior" has clocks 05 -> 03 -> 07. Only the sources contradict
    # each other. The same first two sources can also be concurrent.
    if order in ("early", "prior"):
        assert row["state"] == "unverified" and "evidence" not in row
    else:
        assert row["state"] == "recovered"
    data["tool_calls"].reverse()
    assert _one(data)["state"] == row["state"]


@pytest.mark.parametrize("kind", ["omit", "error", "other"])
def test_missing_optional_exclusion_can_veto_but_unrelated_rows_cannot(kind):
    result = _one(_trial(kind, "ordinary"))
    assert len(result["hints"]) == 1
    assert result["state"] == ("unverified" if kind == "omit" else "recovered")


@pytest.mark.parametrize("kind", ["bounds", "order", "both", "omit"])
def test_wider_veto_scope_never_supplies_a_new_anchor_or_pair(kind):
    first, second = pair_pages()
    if kind == "omit":
        second = _change(_open(_error(), first[1].splitlines()[0]), "omit")
    else:
        first = _change(first, kind)
    result = _one(_archive(first, second))
    assert result["state"] == ("unresolved" if kind == "omit" else "unverified")
    assert "evidence" not in result


@pytest.mark.parametrize("kind", ["open", "damaged", "no_clock"])
def test_bad_peer_cannot_supply_a_comparable_execution_clock(kind):
    first, second = pair_pages()
    params, body = _time(_open(first[1].splitlines()[0]), "05:00")
    if kind == "open":
        peer = _time((params, body), "01:30")
    else:
        old, new = (
            ("Showing all 1", "Showing all 2")
            if kind == "damaged"
            else ("- Query executed at: ", "- Maybe: ")
        )
        assert old in body
        peer = params, body.replace(old, new)
    assert _one(_archive(first, peer, second))["state"] == "recovered"


@pytest.mark.parametrize("variant", ["order", "session", "tag", "same"])
def test_clock_only_receipt_requires_the_same_decoded_completion(variant):
    first, second = pair_pages()
    row = json.loads(first[1].splitlines()[0])
    if variant == "order":
        row = dict(reversed(row.items()))
    elif variant == "session":
        row["session"] = "different-session"
    elif variant == "tag":
        row["marker"] = "changed"
    peer = _change(_time(_open(row), "05:00"), "omit")
    result = _one(_archive(first, peer, second))
    assert result["state"] == ("unverified" if variant in ("order", "same") else "recovered")
    assert len(result["hints"]) == 1
