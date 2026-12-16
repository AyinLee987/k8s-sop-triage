"""Synthetic populations for the aggregate-only local budget comparison."""

import json
from copy import deepcopy
from fractions import Fraction

import pytest
from test_review_retry import _pool

from scripts import review_retry as base
from scripts import review_retry_budget as batch
from scripts import review_retry_report as view
from triage import retry_queue as queue


@pytest.fixture(scope="module")
def plans():
    screens, labels = _pool(
        (("tools", "tools", "none"), (False, False, True)),
        (("tools", "none", "none"), (True, True, True)),
        (("none",) * 3, (True, True, True)),
        (("none",) * 3, (True, True, True)),
    )
    capped = base._evaluate(screens, base.freeze(screens), labels)["plans"]
    shared = batch.evaluate(batch.freeze(screens, policies=queue.CONTROLLED), labels, screens.keys())
    return shared, capped


def test_compare_depth_and_its_own_blind_control(plans):
    data = view.project(*plans)
    assert len(data) == 7
    original = data["123"]["shared"]["2"]
    assert original["depth"]["passed"] == 3.5
    assert original["blind_depth"]["passed"] == 3.25
    assert original["depth"]["improved"] == 0.5
    assert original["depth"]["worse"] == 0
    assert original["blind"]["passed"] == original["breadth"]["passed"] == 3
    assert data["123"]["capped"][0]["oracle"] == 3
    assert data["123"]["capped"][1]["oracle"] == 4
    means = data["mean"]["shared"]["4"]
    for p, row in means.items():
        sources = [r for r in plans[0] if r["policy"] == p and r["budget"] == 4]
        assert row["tokens"] == float(sum(Fraction(r["means"]["tokens"]) for r in sources) / 6)
        assert row["low"] == min(r["min_tokens"] for r in sources)
        assert row["high"] == max(r["max_tokens"] for r in sources)


@pytest.mark.parametrize("issue", ["missing", "duplicate", "unknown", "budget", "capped", "mismatch"])
def test_reject_incomplete_or_incompatible_comparisons(plans, issue):
    shared, capped = deepcopy(plans)
    if issue == "missing":
        shared.pop()
    elif issue == "duplicate":
        shared.append(shared[0])
    elif issue == "unknown":
        shared[-1]["policy"] = "other"
    elif issue == "budget":
        shared[0]["budget"] = 5
    elif issue == "capped":
        capped.pop(0)
    else:
        shared[3]["means"]["first_passed_final"] = "4"
    with pytest.raises(ValueError):
        view.project(shared, capped)


def test_only_numeric_aggregates_and_fixed_keys_reach_the_browser(plans):
    shared, capped = deepcopy(plans)
    shared[0]["private"] = "private-term"
    capped[0]["selected"]["secret"] = "private-term"
    data = view.project(shared, capped)
    page = view.render(data)
    assert all(
        term not in page
        for term in ("FL01", "private-term", "http://", "https://", "fetch(", "innerHTML", view._MARKER)
    )
    assert "default-src 'none'" in page
    marker = '<script type="application/json" id="data">'
    assert json.loads(page.split(marker)[1].split("</script>")[0]) == data
    assert "</script><img" not in view.render({"marker": "</script><img>"})


def test_export_requires_a_fresh_html_file(monkeypatch, tmp_path, plans):
    monkeypatch.setattr(view, "collect", lambda: view.project(*plans))
    unknown = tmp_path / "out.txt"
    with pytest.raises(SystemExit):
        view.main(["--out", str(unknown)])
    assert not unknown.exists()
    target = tmp_path / "out.html"
    view.main(["--out", str(target)])
    assert target.read_text(encoding="utf8") == view.render(view.project(*plans))
    target.write_bytes(b"keep")
    with pytest.raises(SystemExit):
        view.main(["--out", str(target)])
    assert target.read_bytes() == b"keep"
