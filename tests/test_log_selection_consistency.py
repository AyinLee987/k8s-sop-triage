"""Check literal exclusions against the input text, before display-only container labels."""

import pytest
from test_log_selection_observer import _history, _inspect, _reviewed, empty, page


@pytest.mark.parametrize("include", ["NullPointerException", "taskNuLL|NULLpointer"])
def test_every_literal_branch_implies_exclusion_even_on_an_empty_page(include):
    # Time filtering cannot explain a gap between matched and excluded here.
    history = _history(
        ("no_data", empty(10, 4, 3, filter=include)),
        ("success", page(include=include)),
        ("no_data", empty(10, 4, 4, filter=include)),
        batch=3,
    )
    notices = _reviewed(history)
    assert [notice["position"] for notice in notices] == [3]
    assert notices[0]["matched"] == notices[0]["excluded"] == 4


def test_one_alternative_without_null_can_survive_case_insensitive_filtering():
    history = _history(("success", page(include="NullPointerException|PRIVATE-PATTERN")))
    (notice,) = _reviewed(history)
    assert notice["matched"] > notice["excluded"] > 0 and notice["shown"] == 1


def _prefixed(prefix, *, multiple=True):
    params, body = page(limit=2)
    first, second, footer = body.split("\n", 2)
    if multiple:
        footer = footer.replace("Total logs found", "- Container(s): Multiple containers\nTotal logs found")
    return _history(("success", (params, f"{prefix}{first}\nserver: {second}\n{footer}")))


def test_multi_container_labels_are_added_after_exclusion():
    normal = _inspect(_prefixed("worker: "))
    (notice,) = normal["notices"]
    assert notice["multiple_containers"] and notice["shown"] == 2
    assert _inspect(_prefixed("null-exporter: ")) == normal
    assert _inspect(_prefixed("frontend-test-private/null-exporter: ")) == normal


@pytest.mark.parametrize(
    "prefix",
    [
        "worker: NuLLPointerException ",
        "worker: null-exporter: ",
        "null-exporter: task=NULL ",
        "bad null-exporter: ",
        "null-exporter:",
        "another-pod/server: ",
        "frontend-test-private/server/extra: ",
        "a" * 64 + ": ",
        "wrong_label: ",
        "frontend-test-private/server: retained NuLL",
    ],
)
def test_one_valid_label_cannot_hide_retained_text_or_a_malformed_prefix(prefix):
    assert _reviewed(_prefixed(prefix)) == []


def test_single_container_prefix_is_part_of_the_log_content():
    assert _reviewed(_prefixed("null-exporter: ", multiple=False)) == []
