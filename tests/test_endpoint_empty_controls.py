"""Check the distinction between no API items, a true filter miss and lost rows."""

from copy import deepcopy
from itertools import product

import pytest

from scripts import endpoint_empty_controls as control
from triage import endpoint_evidence


def _summary(params, results, total):
    data = {
        "results": results,
        "total_items_processed": total,
        "matches_found": len(results),
        "scope": {
            "namespace": params["namespace"],
            "resource": params["kind"],
            "api_version": "discovery.k8s.io/v1",
            "label_selector": params["label_selector"],
            "field_selector": params["field_selector"],
        },
        "notes": [],
        "stderr": None,
    }
    before = deepcopy((params, data))
    result = endpoint_evidence.summarize(params, data, address_states=True)
    assert (params, data) == before
    return result


@pytest.mark.parametrize("choice,wrapped", tuple(product(control._FILTERS, [False, True])))
def test_empty_api_does_not_run_the_constructor(choice, wrapped):
    params = control._params(choice, wrapped)
    for field in (None, "metadata.name=paymentservice-first"):
        params["field_selector"] = field
        result = _summary(params, [], 0)
        assert result and not any(result.values())
        assert _summary(params, [[]], 0) is None


@pytest.mark.parametrize("wrapped,pages", tuple(product([False, True], [1, 2])))
@pytest.mark.parametrize("choice", tuple(control._FILTERS))
def test_zero_with_processed_objects_needs_a_possible_filter_miss(choice, wrapped, pages):
    params = control._params(choice, wrapped)
    results = [[] for _ in range(pages)] if wrapped else []
    result = _summary(params, results, 2)
    if choice == "excluded":
        assert result and not any(result.values())
    else:
        assert result is None
    if wrapped:
        assert _summary(params, [], 2) is None


@pytest.mark.parametrize("wrapped", [False, True])
@pytest.mark.parametrize(
    "pattern,valid",
    [
        ('select(.metadata.name=="paymentservice-first")', False),
        ('select(.metadata.name=="paymentservice-second")', True),
        ('select(.metadata.labels["kubernetes.io/service-name"]|test("^payment"))', False),
        ('select(.metadata.labels["kubernetes.io/service-name"]|test("^shipping"))', True),
        ('select(.metadata.labels["kubernetes.io/service-name"]|test(".*"))', False),
        ('select(.metadata.labels["zone"]=="east")', True),
        ('select(.metadata.labels["zone"]=="east" or .metadata.name=="paymentservice-first")', False),
    ],
)
def test_field_and_label_filters_keep_their_meaning_when_empty(wrapped, pattern, valid):
    params = control._params("all", wrapped)
    params["field_selector"] = "metadata.name=paymentservice-first"
    params["jq_expr"] = params["jq_expr"].replace(".items[]|", ".items[]|" + pattern + "|")
    result = _summary(params, [[]] if wrapped else [], 1)
    assert (result is not None) == valid
    if valid:
        assert not any(result.values())
