"""R403. Reconcile the sealed first registrations and held-back service labels."""

import pytest

from scripts import handoff_first_result as r
from scripts import handoff_review_view as page


@pytest.fixture(scope="module")
def result():
    return r.verified()


def test_choices_and_intents(result):
    actual, _ = r.run.verified()
    labels = r.previous.verified()["labels"]
    score = result["score"]
    assert score["n"] == len(actual) == 90
    assert sorted(k for k, v in actual.items() if not v) == score["missing"]
    for group in ("all", "send", "hold"):
        replies = {
            k: v
            for k, v in actual.items()
            if v and (group == "all" or v["dispatch"] == group)
        }
        wrong = sorted(
            k for k, v in replies.items() if labels[k]["service"] != v["service"]
        )
        assert score[group]["wrong"] == wrong
        assert score[group]["n"] == len(replies)
        assert score[group]["hit"] == len(replies) - len(wrong)
        if group != "hold":
            key = "advance" if group == "all" else "send_eligible"
            assert score[key] == (
                len(wrong) >= 5 and len({labels[k]["service"] for k in wrong}) >= 2
            )


def test_equal_population(result):
    score = result["score"]
    for method, n in (("metric", 73), ("trace", 48), ("combined", 74)):
        b = score["baselines"][method]
        assert b["all_hit"] == n
        assert score["all"]["hit"] - b["valid_hit"] == len(b["win"]) - len(b["loss"])


def test_exact_remaining_registration_error(result):
    score = result["score"]
    assert score["missing"] == ["q007"]
    assert score["all"]["wrong"] == score["hold"]["wrong"] == ["q025"]
    assert (
        score["all"]["hit"] == 88 and score["send"]["hit"] == score["send"]["n"] == 76
    )
    assert not score["advance"] and not score["send_eligible"]
    choices, _ = r.run.verified()
    assert choices["q025"]["service"] == "frontend"
    assert all(
        choices[k]["service"] == "checkoutservice" and choices[k]["dispatch"] == "send"
        for k in ["q015", "q060"]
    )
    plan, stage = r.run.t.prepare()
    assert plan["names"] == stage.schema["properties"]["service"]["enum"]
    assert plan["names"][4] == "checkoutservice"


def test_page():
    assert page.render() == r.run.t.DOC.with_suffix(".html").read_text(encoding="utf8")


def test_digest(monkeypatch):
    monkeypatch.setattr(r, "DIGEST", "0" * 64)
    with pytest.raises(ValueError):
        r.verified()
