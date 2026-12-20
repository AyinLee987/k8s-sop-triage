"""One stopped answer can warrant two different, independent business questions."""

import json
from copy import deepcopy

import pytest
from test_catalog_answer import draft, live, route
from test_checkout_exclusions import _history, log, reply
from test_decision_preview_observer import _walk
from test_decision_previews import _check, _run

from triage import decision_previews, holmes_io


def combined(*, front=True, exclude=True, checkout=True):
    history = [*live(), *_history(log())[1:]]
    pending = route() if front else draft()
    content = pending["content"]
    block = holmes_io.json_fence(content)
    body = json.loads(content[block.body_start : block.body_end] if block else content)
    other = json.loads(reply()["content"])
    if exclude:
        body["not_causes"] += other["not_causes"]
    if checkout:
        body["unexplained"] += other["unexplained"]
    updated = json.dumps(body)
    pending["content"] = (
        content[: block.body_start] + updated + "\n" + content[block.body_end :] if block else updated
    )
    return [*history, pending]


@pytest.mark.parametrize("front", [True, False])
@pytest.mark.parametrize("scope", decision_previews.SCOPES)
@pytest.mark.parametrize("evidence", [False, True])
def test_two_reviews_can_coexist_without_an_answer_replacement(front, scope, evidence):
    h = combined(front=front)
    before = deepcopy(h)
    actor, alerts = _walk(h, scope, evidence=evidence)
    note = _check(h, scope=scope, evidence=evidence)
    assert actor.checkout_check == note.get("checkout_check")
    assert actor.catalog_check == note.get("catalog_check")
    assert bool(actor.checkout_check) == bool(actor.catalog_check) == evidence
    if evidence:
        assert actor.checkout_check["turn"] == actor.catalog_check["turn"] == 5
        assert actor.checkout_check["source"]["issued"] == 4
        assert actor.checkout_check["field"] == f"unexplained.{0 if front else 1}"
        assert actor.checkout_check["questions"][0]["field"] == "not_causes.1.why"
    assert not alerts and not note["tool"] and not note["answer"]
    actor.inspect_choices(None)
    assert not actor.checkout_check and not actor.catalog_check and h == before


@pytest.mark.parametrize("exclude,checkout", [(False, True), (True, False), (False, False)])
def test_no_gap_or_no_exclusion_keeps_only_the_catalog_question(exclude, checkout):
    rows = combined(exclude=exclude, checkout=checkout)
    actor, _ = _walk(rows, "fields", evidence=True)
    assert actor.catalog_check and actor.checkout_check is None


@pytest.mark.parametrize("at", [1, 3, 5, 7])
def test_loss_of_one_reply_does_not_suppress_the_other_question(at):
    h = combined()
    h[at].update(status="error", content="")
    note = _check(h, evidence=True)
    assert ("catalog_check" in note) == (at == 7)
    assert ("checkout_check" in note) == (at != 7)


def test_two_questions_from_one_cli_input_do_not_inflate_preview_counts():
    raw = json.dumps(combined()).encode()
    old = json.loads(_run(raw, "--json").stdout)
    new = json.loads(_run(raw, "--json", "--evidence").stdout)
    (a,) = new.pop("catalog_checks")
    (b,) = new.pop("checkout_checks")
    assert old == new and new["runs"] == 1 and new["selected"] == 0
    assert a["run"] == b["run"] is None and a["turn"] == b["turn"]
    text = _run(raw, "--evidence").stdout.decode()
    assert "下单的等待" in text and "推荐列表" in text and "每行商品的换汇和运费换汇" in text
    assert "private" not in text + str(b) and "2026-01" not in text + str(b)
    assert "下单的等待" not in _run(raw).stdout.decode()
    assert b["questions"][0]["methods"] == ["GetProduct", "Convert", "GetQuote"]
    assert all(
        x not in str(b) + text
        for x in (
            "productcatalogservice",
            "currencyservice",
            "shippingservice",
            "emailservice",
            "private",
            "boutique/deployment",
        )
    )
