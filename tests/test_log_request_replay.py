import json

import pytest
from test_log_funnel import page
from test_log_handoff_pages import record
from test_visible_failures import CODE, METHOD, MS, PATH, pair

from scripts import log_request_replay as replay
from triage import log_excerpt, retained_requests


def investigation(*pages):
    sources = []
    for rows in pages:
        args, text = page(total=len(rows), available=len(rows), include=None, exclude=None, limit=len(rows))
        text = text.replace("2026-01-01T00:00:00Z", "2026-01-02T14:01:30Z")
        payload = "\n".join(r if type(r) is str else json.dumps(r) for r in rows)
        sources.append(("success", (args, "\n".join([payload, *text.splitlines()[len(rows) :]]))))
    return record(*sources)


def test_first_view_can_supply_half_a_pair_only_from_the_same_page():
    err, done = pair()
    raw = investigation([err, done], ["other"])
    raw["tool_calls"].reverse()
    rows, bodies, requests = retained_requests.inspect(raw)
    assert [row["call"] for row in rows] == [2, 1]
    assert len(requests) == 1 and requests[0].page == 0
    scores = replay.measure(bodies, requests, 1)
    assert scores["failed"]["first"] == 1 and scores["paired"]["first"] == 0
    assert all(scores["paired"][key] == 1 for key in ("hidden", "in_pool", *log_excerpt.MODES))


def test_cross_page_union_never_establishes_a_pair_even_if_a_third_page_could_prove_it():
    err, done = pair()
    _, _, requests = retained_requests.inspect(investigation([err, "ok"], [done, "ok"], [err, done, "ok"]))
    assert len(requests) == 2
    for visible in ({(0, 0), (1, 0)}, {(0, 0), (2, 1)}, {(1, 0), (2, 0)}):
        seen = replay.witnesses(requests, visible)
        assert len(seen["failed"]) == 1 and not seen["paired"]
    assert len(replay.witnesses(requests, {(2, 0), (2, 1)})["paired"]) == 1


@pytest.mark.parametrize("same", [True, False])
@pytest.mark.parametrize("change", [{CODE: 200}, {CODE: 500.0}, {MS: 12.0}, {"session": "changed"}])
def test_a_hidden_conflict_can_never_create_a_pair_on_a_shortened_screen(same, change):
    err, done = pair()
    other = {**done, **change}
    raw = investigation([err, other, done, "ok"]) if same else investigation([err, done, "ok"], [other, "ok"])
    _, bodies, requests = retained_requests.inspect(raw)
    assert not requests
    if same:
        for mode in log_excerpt.MODES:
            assert log_excerpt.select(bodies, 1, byte_cap=4096, mode=mode).indexes == ((0, 0), (0, 2))
    assert not any(replay.measure(bodies, requests, 1)["paired"].values())


def test_bad_archive_may_veto_but_never_supply_a_witness():
    err, done = pair()
    raw = investigation([err, done], [{**done, CODE: 200}])
    raw["tool_calls"][1]["result"]["data"] += "extra"
    rows, _, requests = retained_requests.inspect(raw)
    assert len(rows) == 1 and not requests


def test_a_start_after_the_error_prevents_pairing_on_every_other_page():
    err, done = pair()
    start = {**err, "message": "request started", "timestamp": done["timestamp"]}
    _, _, requests = retained_requests.inspect(investigation([err, done], [start]))
    (item,) = requests
    assert item.status == 500 and not item.error


def test_overlapping_pages_and_exact_copies_offer_alternative_witnesses_only():
    err, done = pair()
    _, bodies, requests = retained_requests.inspect(investigation([err, done, err, done], [done, err]))
    assert len(requests) == 2 and requests[0].number == requests[1].number
    assert requests[0].error == (0, 2) and requests[0].done == (1, 3)
    scores = replay.measure(bodies, requests, 2)
    for key in ("completed", "failed", "paired"):
        assert scores[key]["first"] == 1 and scores[key]["hidden"] == 0
    assert "synthetic-id" not in repr(requests)


@pytest.mark.parametrize("ms,hits", [(179.99, 0), (180, 1), ("180.0", 1)])
def test_checkout_and_generic_slow_requests_have_separate_counts(ms, hits):
    checkout = pair("first", **{CODE: "200", METHOD: "POST", PATH: "/cart/checkout", MS: ms})[1]
    root = pair("second", **{MS: "453", CODE: 200})[1]
    probe = pair("third", **{MS: 450, PATH: "/_healthz"})[1]
    _, bodies, requests = retained_requests.inspect(investigation([checkout, root, probe, "shown"]))
    scores = replay.measure(bodies, requests, 1)
    assert scores["completed"]["hidden"] == 2 and scores["slow"]["hidden"] == 1 + hits
    assert scores["slow_checkout"]["hidden"] == hits


def test_no_ranking_can_recover_a_pair_with_both_mates_outside_its_pool():
    first, second = pair("first"), pair("second")
    _, bodies, requests = retained_requests.inspect(investigation([*first, *second, "tail"]))
    scores = replay.measure(bodies, requests, 1)
    assert scores["paired"]["hidden"] == 2 and scores["paired"]["in_pool"] == 0
    assert scores["failed"]["in_pool"] == 1
    assert not any(scores["paired"][mode] for mode in log_excerpt.MODES)


def test_cited_payload_can_be_exactly_one_byte_too_long():
    _, bodies, requests = retained_requests.inspect(investigation([*pair(), "tail"]))
    size = log_excerpt.select(bodies, 1, mode="single", byte_cap=4096).bytes
    for cap, hits in [(size - 1, 0), (size, 1)]:
        scores = replay.measure(bodies, requests, 1, cap)
        assert scores["paired"]["in_pool"] == 1
        assert all(scores["paired"][mode] == hits for mode in log_excerpt.MODES)


def test_summary_only_and_fresh_output(monkeypatch, tmp_path, capsys):
    raw = investigation([*pair(), "shown"])
    summary = replay._totals([raw, raw])
    assert summary["original"]["runs"] == summary["cohort"]["10"]["paired"]["first"] == 2
    dest = tmp_path / "out.json"
    monkeypatch.setattr(replay, "audit", lambda: summary)
    replay.main(["--out", str(dest)])
    assert json.loads(dest.read_bytes()) == summary
    text = capsys.readouterr().out + dest.read_text()
    assert all(s not in text for s in ("private", "synthetic-id", "shown", "request error", "http.req."))
    with pytest.raises(SystemExit):
        replay.main(["--out", str(dest)])
    assert json.loads(dest.read_bytes()) == summary


@pytest.mark.parametrize("padding", [" ", "    ", "\t", "\t "])
def test_legal_initial_json_whitespace_preserves_all_coordinates(padding):
    err, done = pair()
    _, bodies, requests = retained_requests.inspect(investigation([padding + json.dumps(err), done]))
    assert bodies[0].startswith(padding)
    (item,) = requests
    assert item.done == (1,) and item.error == (0,)


@pytest.mark.parametrize("reverse", [True, False])
def test_a_disqualified_page_can_still_reveal_a_conflict(reverse):
    err, done = pair()
    bad = pair("other", container="log-shipper")[1]
    pages = [[err, done], [{**done, CODE: 200}, bad]]
    rows, _, requests = retained_requests.inspect(investigation(*(pages[::-1] if reverse else pages)))
    assert len(rows) == 2 and not requests
    rows, _, requests = retained_requests.inspect(investigation([err, done, bad]))
    assert len(rows) == 1 and not requests


@pytest.mark.parametrize("reverse", [True, False])
def test_missing_archive_and_mixed_rows_together_cannot_conceal_a_visible_contradiction(reverse):
    err, done = pair()
    pages = [[err, done], [{**done, CODE: 200}, pair("separate", container="log-shipper")[1]]]
    raw = investigation(*(pages[::-1] if reverse else pages))
    raw["tool_calls"][0 if reverse else 1]["result"]["data"] += "extra"
    rows, _, requests = retained_requests.inspect(raw)
    assert len(rows) == 1 and not requests


def test_all_masks_of_two_overlapping_or_conflicting_replies():
    err, done = pair()
    source = {"e": err, "d": done, "x": {**done, CODE: 200}}
    shapes = ("e", "d", "x", "ed", "de", "eed", "edd", "ded", "exd")
    count = 0
    for left in shapes:
        for right in shapes:
            pair_shapes = (left, right)
            _, _, requests = retained_requests.inspect(
                investigation(*[[source[k] for k in s] for s in pair_shapes])
            )
            indexes = [(p, i) for p, s in enumerate(pair_shapes) for i in range(len(s))]
            for mask in range(2 ** len(indexes)):
                coords = {key for bit, key in enumerate(indexes) if mask & (1 << bit)}
                selected = [
                    {s[i] for i in range(len(s)) if (p, i) in coords} for p, s in enumerate(pair_shapes)
                ]
                seen = replay.witnesses(requests, coords)
                assert len(seen["failed"]) == int(
                    "x" not in left + right and any("d" in row for row in selected)
                )
                assert len(seen["paired"]) == int(
                    "x" not in left + right and any({"e", "d"} <= row for row in selected)
                )
                count += 1
    assert count == 2116
