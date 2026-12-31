"""R405. Check the original population even when a reply was rejected."""

import pytest

from scripts import ticket_first_result as r
from scripts import ticket_follow_view as view


@pytest.fixture(scope="module")
def result():
    return r.verified()


def test_denominators_and_gates(result):
    labels = result["labels"]
    d = r.prefix.verified()
    score = result["score"]
    answers, usage = r.run.verified()
    assert len(labels) == score["n"] == score["eligible"] == 78
    assert score["outside"] == sorted(
        k for k, p in labels.items() if p["service"] not in d["services"]
    )
    assert usage["valid"] == sum(v is not None for v in answers.values())
    for group in ("all", "send", "hold"):
        picked = {
            k: v["service"]
            for k, v in answers.items()
            if v and (group == "all" or v["dispatch"] == group)
        }
        wrong = [k for k, pick in picked.items() if pick != labels[k]["service"]]
        selectable = {k for k in wrong if labels[k]["service"] in d["services"]}
        assert score[group]["n"] == len(picked)
        assert score[group]["wrong"] == sorted(wrong)
        assert score[group]["selectable_wrong"] == sorted(selectable)
        if group != "hold":
            field = "advance" if group == "all" else "send_eligible"
            assert score[field] == (
                len(selectable) >= 5
                and len({labels[k]["service"] for k in selectable}) >= 2
            )


def test_board_delta(result):
    d = r.prefix.verified()
    labels = result["labels"]
    s = result["score"]
    m = s["metric"]
    assert m["valid"]["hit"] + len(m["win"]) - len(m["loss"]) == s["all"]["hit"]
    missed = []
    for k, p in d["pages"].items():
        services = {name.split("_")[0].replace("-db", "") for name, x in p["metrics"]}
        if labels[k]["service"] not in services:
            missed.append(k)
    assert m["all"]["uncovered"] == sorted(missed)


def test_render():
    assert view.render() == r.t.DOC.with_suffix(".html").read_text(encoding="utf8")


def test_digest(monkeypatch):
    monkeypatch.setattr(r, "DIGEST", "0" * 64)
    with pytest.raises(ValueError):
        r.verified()
