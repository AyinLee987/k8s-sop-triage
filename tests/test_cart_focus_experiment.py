"""Exercise request selection and exact evidence scoring without installed Holmes or Go."""

import re
from collections import Counter

import pytest
from test_cart_filter import lines
from test_log_funnel import page

from experiments.business import cart_focus as task


def test_all_failure_classes_are_equally_observable_and_preserve_local_order():
    counts = Counter()
    for _, order in task._orders():
        assert sorted(order) == list(range(19))
        for i in range(0, 16, 4):
            assert [v for v in order if i <= v < i + 4] == list(range(i, i + 4))
        for name in task._SELECTORS:
            first = [v for v in order if v in task.f._eligible(name)][-3:]
            counts.update(v // 4 for v in first if v != 18)
    assert counts == {0: 22, 1: 22, 2: 22, 3: 22}


def _render(api, original, order, args, eligible):
    # Independent local rendering of the fixed, synthetic patterns only.
    expr = re.compile(args["filter"], re.IGNORECASE)
    seen = [i for i in order if expr.search(original[i])]
    assert sorted(seen) == sorted(eligible)
    n = len(seen)
    shown = seen[-args["limit"] :]
    params, text = page(
        total=19,
        matched=n,
        excluded=0,
        available=n,
        include=args["filter"],
        exclude=None,
        limit=args["limit"],
        window=False,
    )
    footer = text.split("\n", len(shown))[-1]
    return params, "\n".join([*[original[i] for i in shown], footer]), shown


def _stub(monkeypatch):
    monkeypatch.setattr(task.f, "_wire", lambda lines, order: tuple(lines))
    monkeypatch.setattr(task.retained, "_parse", lambda api, wire, pod: wire)
    monkeypatch.setattr(task.retained, "_fields", lambda data: data)
    monkeypatch.setattr(task.f, "_render_checked", _render)


def test_page_with_another_error_is_not_target_recovery(monkeypatch):
    _stub(monkeypatch)
    trials = task.experiment(None, lines())
    stats = trials["summary"]
    assert stats["targets"] == stats["same_first_reply"] == 88
    assert stats["followups"] == 704
    assert trials["target_counts"] == [22] * 4
    positive = stats["present"]
    assert [positive[a]["target_recovered"] for a in task._ARMS] == [0, 16, 88, 88]
    assert positive["events"]["other_pairs_only"] == 28
    assert positive["id"]["rows"] == positive["events"]["rows"] == 264
    assert positive["all_events"]["rows"] == 792
    assert not any(x["target_recovered"] for x in stats["missing"].values())
    assert stats["missing"]["all_events"]["other_pairs_only"] == 88


def test_score_cannot_substitute_a_success_or_unrelated_request(monkeypatch):
    _stub(monkeypatch)
    monkeypatch.setattr(task.cart_focus, "link", lambda *args: None)
    with pytest.raises(ValueError):
        task.experiment(None, lines())
