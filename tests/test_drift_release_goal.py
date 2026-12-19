"""Explicit one-batch release requirements must never be inferred from tool arguments."""

import json
from copy import deepcopy

import pytest

from scripts import release_goal_controls as fixture
from triage import release_goal

_START = [{"role": "user", "content": "private-ticket"}]


def _begin(goal, history=None):
    return release_goal.begin(history or _START, namespace="boutique", required=goal, compacted=False)


def _draft(*keys, declared=None):
    draft = fixture._draft(keys[0], declared)
    for i, key in enumerate(keys[1:], 2):
        [call] = fixture._draft(key, None)["tool_calls"]
        draft["tool_calls"].append(dict(call, id=f"private-{i}"))
    return draft


def _change(draft, **params):
    fn = draft["tool_calls"][0]["function"]
    fn["arguments"] = json.dumps({**json.loads(fn["arguments"]), **params})
    return draft


def _read(draft, goal="revision"):
    h = [*deepcopy(_START), draft]
    before = deepcopy(h)
    result = _begin(goal)(h, compacted=False)
    assert h == before
    assert not any(k in str(result) for k in ("private", "boutique", "jq_expr", "synthetic", "metadata."))
    return result


@pytest.mark.parametrize("goal", [None, "revision", "first_image"])
@pytest.mark.parametrize("declared", [None, "revision", "first_image"])
@pytest.mark.parametrize("key", ["id", "revision", "first_image", "both"])
def test_declaration_never_grants_a_task_or_changes_the_field_requirement(goal, declared, key):
    row = _read(_draft(key, declared=declared), goal)
    assert row["declared"] == declared and row["required"] == goal
    if not goal:
        assert row["state"] == "unassigned" and "issued" not in row
    else:
        seen = key in ("both", goal)
        assert row["state"] == ("requested" if seen else "missing")
        assert row["issued"] == [1] and row["requested_by"] == ([1] if seen else [])


@pytest.mark.parametrize(
    "params",
    [
        {"namespace": "other"},
        {"namespace": None},
        {"kind": "services"},
        {"field_selector": "metadata.name=x"},
        {"label_selector": "tier=private"},
        {"jq_expr": ".items[] | {x:.metadata}"},
        {"jq_expr": ".items[] | {x:.metadata.name, y:.metadata.name}"},
        {"jq_expr": ".items[] | {n:.metadata.name} | ."},
        {"jq_expr": '.items[] | {x:.metadata.annotations["deployment.kubernetes.io/revision"]}'},
        {"jq_expr": ".items[] | select(.ok) | {n:.metadata.name}"},
        {"extra": None},
    ],
)
def test_an_ambiguous_call_is_not_evidence_for_a_batch_wide_omission(params):
    row = _read(_change(_draft("revision", "first_image"), **params))
    assert row["state"] == "unknown" and row["unverified"] == [1]


def test_one_parallel_call_can_cover_another_and_never_by_a_text_mention():
    draft = _draft("first_image", "revision")
    draft["content"] = "private [[release:first_image]]"
    row = _read(draft)
    assert row["declared"] is None
    assert row["state"] == "requested" and row["requested_by"] == [2]
    assert _read(draft, "first_image")["requested_by"] == [1]
    assert _read(_change(draft, kind="pods"))["requested_by"] == [2]


@pytest.mark.parametrize("damage", ["mixed", "compact", "changed", "unknown", "seen", "other", "tag"])
def test_only_the_immediately_next_uncompacted_choice_on_the_original_branch(damage):
    finish = _begin("revision")
    h = deepcopy(_START)
    draft = _draft("revision")
    if damage == "mixed":
        draft["tool_calls"] *= 2
    elif damage == "changed":
        h[0]["content"] = "alias"
    elif damage == "unknown":
        draft["type"] = "different"
    elif damage == "seen":
        h.append(draft)
    elif damage == "other":
        draft["role"] = "user"
    elif damage == "tag":
        draft["content"] = next(iter(release_goal.drift_prompt._TEMPORARY_MARKS))
    assert finish([*h, draft], compacted=damage == "compact") is None
    assert finish([*_START, _draft("revision")], compacted=False) is None


def test_cache_only_change_and_success_consume_the_ticket():
    finish = _begin("first_image")
    prefix = [dict(_START[0], token_count=10), _draft("revision")]
    assert finish(prefix, compacted=False)["state"] == "missing"
    assert finish(prefix, compacted=False) is None
    assert _begin("arbitrary") is None
    assert release_goal.begin(_START, namespace="", required="revision", compacted=False) is None
    assert release_goal.begin(_START, namespace="boutique", required="revision", compacted=True) is None


def test_checked_prior_batch_preserves_global_coordinates_and_excludes_its_own_fields():
    from test_drift_metadata_rows import _ROW, _origin, _page
    from test_tool_localization_query import _raw

    history = _raw([_origin(), _page([_ROW])])["messages"][:-1]
    finish = _begin("revision", history)
    row = finish([*history, _draft("first_image")], compacted=False)
    assert row["state"] == "missing" and row["turn"] == 2 and row["issued"] == [3]
    assert _begin("revision", history[:-1]) is None


def test_bad_table_path_never_satisfies_revision_and_unsupported_extra_tool_abstains():
    draft = _draft("revision")
    fn = draft["tool_calls"][0]["function"]
    fn["name"] = "kubernetes_tabular_query"
    args = {**fixture.fixtures._SCOPE, "columns": "N:.metadata.name,R:" + fixture.fixtures._TABLE["v"]}
    fn["arguments"] = json.dumps(args)
    assert _read(draft)["state"] == "unknown"
    args["columns"] = "N:.metadata.name,R:" + fixture.fixtures._TABLE["i"]
    fn["arguments"] = json.dumps(args)
    assert _read(draft)["state"] == "missing"
    assert _read(draft, "first_image")["state"] == "requested"
    fn["name"] = "unknown"
    assert _read(draft)["state"] == "unknown"
