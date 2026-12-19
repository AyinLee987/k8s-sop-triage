"""Fixed pairing controls. The names in a case are the assigned work, never inferred from tool input."""

import pytest
from test_drift_metadata_rows import _TABLE, _origin
from test_table_columns import _REPAIRED, _service, _table
from test_table_dispatch import _reduced
from test_tool_localization_query import _raw

from scripts import drift_proposal_scope

# Uppercase letters are full follow-ups, lowercase letters reduce the output.
# Each tuple of expected pairs is written in source order, before generating any calls.
# The empty table on a follow-up is legal: these tests never award a result.
_NAMES = {"A": "cart-a", "B": "cart-b"}
_CASES = (
    ("A", ("b", "A"), ((1, 3),)),
    ("A", ("b",), ()),
    ("A", ("A", "a"), ((1, 2),)),
    ("A", ("bA",), ((1, 3),)),
    ("A", ("Ab",), ((1, 2),)),
    ("A", ("Aa",), ((1, 2), (1, 3))),
    ("AB", ("AB",), ((1, 3), (2, 4))),
    ("AB", ("BA",), ((1, 4), (2, 3))),
    ("BA", ("AB",), ((1, 4), (2, 3))),
    ("BA", ("BA",), ((1, 3), (2, 4))),
    ("AB", ("B", "A"), ((1, 4), (2, 3))),
    ("BA", ("B", "A"), ((1, 3), (2, 4))),
)
_GOOD = _TABLE.replace("deployment.kubernetes.io", r"deployment\.kubernetes\.io")


def _sample(resource, sources, batches, op):
    initial = []
    for name in sources:
        key = _NAMES[name]
        field = "metadata.name=" + key
        if resource == "services":
            initial.append(_service(field=field))
        else:
            initial.append(_origin(names=(key,), field=field))

    def peer(symbol):
        field = "metadata.name" + op + _NAMES[symbol.upper()]
        if resource == "services":
            return _table(resource, _REPAIRED, field=field) if symbol.isupper() else _reduced(field=field)
        return _table(resource, _GOOD if symbol.isupper() else "N:.metadata.name", field=field)

    groups = [[peer(c) for c in batch] for batch in batches]
    return _raw(initial, *groups)["messages"]


def _pairs(rows):
    return tuple((origin["issued"], p["issued"]) for origin in rows for p in origin["peers"])


@pytest.mark.parametrize("resource", ["services", "replicasets"])
@pytest.mark.parametrize("op", ["=", "=="])
def test_prior_same_kind_rule_is_independent_of_object_assignment(resource, op):
    extra = missing = wrong = expected_count = 0
    for sources, batches, expected in _CASES:
        history = _sample(resource, sources, batches, op)
        rows = drift_proposal_scope.inspect(history, same_kind_only=True)
        assert [row["issued"] for row in rows] == list(range(1, len(sources) + 1))
        prior = _pairs(rows)
        assert prior == tuple(
            (i + 1, 1 + len(sources) + j) for i in range(len(sources)) for j in range(len(batches[0]))
        )
        extra += len(set(prior) - set(expected))
        missing += len(set(expected) - set(prior))
        expected_count += len(expected)
        wrong += int(prior != expected)
    assert (extra, missing, wrong, expected_count) == (14, 3, 10, 18)
