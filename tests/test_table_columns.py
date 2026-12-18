"""Synthetic Kubernetes tables. Only a fully bound diagnostic may support a column preview."""

import json
from copy import deepcopy

import pytest
from test_query_visibility import PRIVATE
from test_table_literals import table
from test_tool_localization_query import _raw
from test_trajectory_cost import SECRET

from triage import table_columns

_NAME = "SYNTH_1:.metadata.name"
_TYPE = "OTHER9:.spec.type"
_PORT = "PORT_27:[.spec.ports[].port]"
_APP = "GROUP29:[.spec.selector.app]"
_PORT_OK = "PORT_27:.spec.ports[*].port"
_APP_OK = "GROUP29:.spec.selector.app"
_LABEL = 'BIND_9:.metadata.labels["kubernetes.io/service-name"]'
_LABEL_OK = r"BIND_9:.metadata.labels.kubernetes\.io/service-name"
_IMAGE = "IMG_A:.spec.template.spec.containers[0].image"
_SECOND = "IMG_B:.spec.template.spec.containers[1].image"
_SERVICE_ERROR = "error: invalid array index .spec.ports["
_LABEL_ERROR = 'error: invalid array index "kubernetes.io/service-name"'
_IMAGE_ERROR = "error: array index out of bounds: index 1, length 1"

_SERVICES = f"{_NAME},{_PORT},{_TYPE},{_APP}"
_REPAIRED = f"{_NAME},{_PORT_OK},{_TYPE},{_APP_OK}"
_REDUCED = f"{_NAME},{_TYPE}"
_CASES = [
    ("services", _SERVICES, _SERVICE_ERROR, "service_columns", [2, 4], _REPAIRED, _REDUCED),
    ("endpointslices", f"{_LABEL},{_NAME}", _LABEL_ERROR, "service_label", [1], f"{_LABEL_OK},{_NAME}", _NAME),
    (
        "deployments",
        f"{_NAME},{_IMAGE},{_SECOND}",
        _IMAGE_ERROR,
        "container_index",
        [3],
        None,
        f"{_NAME},{_IMAGE}",
    ),
    ("deployments", f"{_SECOND},{_NAME}", _IMAGE_ERROR, "container_index", [1], None, _NAME),
]


def _table(kind, columns, *, error=None, count=0, **options):
    names = [column.partition(":")[0] for column in columns.split(",")]
    options.setdefault("header", None if error else "   ".join(names))
    rows = ["   ".join(f"private-value-{i}-{j}" for j in range(len(names))) for i in range(count)]
    item = table(*rows, kind=kind, error=error, **options)
    item["result"]["params"]["columns"] = columns
    return item


def _service(**options):
    return _table("services", _SERVICES, error=_SERVICE_ERROR, **options)


def _later(call, turn, visible, relation, count=1):
    return {"call": call, "turn": turn, "visible_from": visible, "relation": relation, "count": count}


def _check(raw):
    original = deepcopy(raw)
    plans = table_columns.proposals(raw)
    view = table_columns.inspect(raw)
    assert raw == original and isinstance(plans, list)
    if not plans:
        assert view is None
        return []
    assert view == {"version": 1, "rows": [plan.summary for plan in plans]}
    frozen = deepcopy(view)
    note = table_columns.markdown(view)
    assert view == frozen and isinstance(note, str) and note.strip()
    text = json.dumps(view, ensure_ascii=False, allow_nan=False) + note + repr(plans)
    for marker in (
        PRIVATE,
        SECRET,
        "private-value",
        "private-selector",
        "SYNTH_1",
        "GROUP29",
        "PORT_27",
        "BIND_9",
        "IMG_B",
        "invalid array index",
        "array index out of bounds",
        "tool_call_id",
        ".metadata.name",
        ".spec.template.spec",
        "[.spec.ports[].port]",
        "[.spec.selector.app]",
        '.metadata.labels["kubernetes.io/service-name"]',
    ):
        assert marker not in text
    return plans


@pytest.mark.parametrize("kind,columns,error,issue,positions,repaired,reduced", _CASES)
def test_only_explicit_affected_columns_are_repaired_without_changing_scope_or_aliases(
    kind, columns, error, issue, positions, repaired, reduced
):
    scope = {
        "label": "app=private-selector",
        "field": "metadata.name=private-value-0-0",
        "pattern": "private-value",
    }
    failed = _table(kind, columns, error=error, **scope)
    later = [_table(kind, reduced, count=2, **scope)]
    expected = [_later(2, 2, 3, "dropped", 2)]
    if repaired:
        later.append(_table(kind, repaired, count=1, **scope))
        expected.append(_later(3, 2, 3, "repaired"))
    [plan] = _check(_raw([failed], later))
    row = plan.summary
    assert (row["call"], row["turn"], row["visible_from"]) == (1, 1, 2)
    assert row["issue"] == issue and row["columns"] == positions
    offer = issue == "service_columns"
    assert row["action"] == ("preview" if offer else "manual")
    assert sorted(row["later"], key=lambda r: r["call"]) == expected
    if offer:
        assert plan.params == failed["result"]["params"] | {"columns": repaired}
    else:
        assert plan.params is None


def test_reordering_the_unaffected_columns_does_not_move_the_bad_pair_to_fixed_offsets():
    start = f"{_PORT},{_APP},{_TYPE},{_NAME}"
    [plan] = _check(_raw([_table("services", start, error=_SERVICE_ERROR)]))
    assert plan.summary["columns"] == [1, 2] and plan.summary["later"] == []
    assert plan.params["columns"] == f"{_PORT_OK},{_APP_OK},{_TYPE},{_NAME}"


@pytest.mark.parametrize(
    "kind,columns,error",
    [
        ("pods", _SERVICES, _SERVICE_ERROR),
        ("services", f"{_NAME},{_PORT}", _SERVICE_ERROR),
        ("services", f"{_APP},{_PORT}", _SERVICE_ERROR),
        ("services", f"{_PORT},{_APP_OK}", _SERVICE_ERROR),
        ("services", f"{_PORT_OK},{_APP}", _SERVICE_ERROR),
        ("services", _SERVICES.replace(".port]", ".protocol]"), _SERVICE_ERROR),
        ("services", _SERVICES.replace(".selector.app", ".selector.name"), _SERVICE_ERROR),
        ("services", _SERVICES + "," + _NAME, _SERVICE_ERROR),
        ("services", _SERVICES + ",X:.spec.selector.app", _SERVICE_ERROR),
        ("services", _SERVICES.replace("GROUP29", "PORT_27"), _SERVICE_ERROR),
        ("services", _SERVICES + ",X:.other[1]", _SERVICE_ERROR),
        ("services", _SERVICES + ",X:.other.*", _SERVICE_ERROR),
        ("services", _SERVICES + ",X:.metadata..name", _SERVICE_ERROR),
        ("services", _SERVICES + ",X:.metadata.name | .other", _SERVICE_ERROR),
        ("services", _SERVICES + ",X:.other:field", _SERVICE_ERROR),
        ("services", _SERVICES, _LABEL_ERROR),
        ("services", _SERVICES, _SERVICE_ERROR + "other"),
        ("services", _SERVICES, _SERVICE_ERROR + "\nwarning: private-value"),
        ("services", _SERVICES, _SERVICE_ERROR.upper()),
        ("endpoints", _LABEL, _LABEL_ERROR),
        ("endpointslices", _LABEL_OK, _LABEL_ERROR),
        ("endpointslices", _LABEL.replace("service-name", "other-name"), _LABEL_ERROR),
        ("endpointslices", _LABEL, _LABEL_ERROR.replace("service-name", "other-name")),
        ("endpointslices", _LABEL + ",X:.items[0]", _LABEL_ERROR),
        ("deployments", _IMAGE, _IMAGE_ERROR),
        ("deployments", _SECOND.replace("[1]", "[2]"), _IMAGE_ERROR),
        ("deployments", _SECOND.replace(".image", ".name"), _IMAGE_ERROR),
        ("deployments", _SECOND, _IMAGE_ERROR.replace("length 1", "length 0")),
        ("deployments", _SECOND, _IMAGE_ERROR.replace("index 1", "index 0")),
        ("deployments", f"{_SECOND},X:.spec.template.spec.containers[0].name", _IMAGE_ERROR),
    ],
)
def test_diagnostic_resource_and_entire_projection_must_agree(kind, columns, error):
    assert not _check(_raw([_table(kind, columns, error=error)]))


@pytest.mark.parametrize(
    "options",
    [
        {"namespace": "another"},
        {"header": "SYNTH_1 PORT_27 OTHER9 GROUP29"},
        {"notes": ["private-value"]},
        {"count": 1},
        {"scope": {"field_selector": None, "label_selector": "different", "namespace": "boutique"}},
    ],
)
def test_source_requires_unambiguous_scope_and_the_original_error_envelope(options):
    assert not _check(_raw([_service(**options)]))


@pytest.mark.parametrize(
    "candidate",
    [
        _table("services", _REPAIRED),
        _table("services", _REPAIRED, count=1, notes=["truncated"]),
        _table("services", _REPAIRED, count=1, header="Wrong"),
        _table("services", _REPAIRED, count=1, error="warning"),
        _table("services", _REPAIRED, count=1, namespace="other"),
        _table("services", _REPAIRED, count=1, field=""),
        _table("services", _REPAIRED, count=1, label="app=private-selector"),
        _table("services", _REPAIRED, count=1, pattern="private-value"),
        _table("pods", _REPAIRED, count=1),
        _table("services", _SERVICES, count=1),
        _table("services", _REPAIRED.replace(_APP_OK, _APP), count=1),
        _table("services", _REPAIRED.replace("[*]", "[0]"), count=1),
        _table("services", _REPAIRED.replace("PORT_27", "OTHERALIAS"), count=1),
        _table("services", _NAME, count=1),
        _table("services", f"{_NAME},{_APP_OK},{_TYPE}", count=1),
        _table("services", f"{_TYPE},{_NAME}", count=1),
        _table("services", f"{_REDUCED},EXTRA:.metadata.uid", count=1),
    ],
)
def test_only_complete_repairs_or_exact_removal_with_unchanged_parameters_count(candidate):
    [plan] = _check(_raw([_service()], [candidate]))
    assert plan.summary["later"] == []


def test_substituting_container_zero_is_not_a_repair_for_an_unknown_container():
    failed = _table("deployments", f"{_NAME},{_SECOND}", error=_IMAGE_ERROR)
    substituted = _table("deployments", f"{_NAME},{_SECOND.replace('[1]', '[0]')}", count=1)
    [plan] = _check(_raw([failed], [substituted]))
    assert plan.params is None and plan.summary["action"] == "manual" and plan.summary["later"] == []


def test_controls_already_issued_at_error_visibility_cannot_count_as_retries():
    fixed = _table("services", _REPAIRED, count=1)
    removed = _table("services", _REDUCED, count=2)
    raw = _raw([fixed], [_service(), removed], [fixed], [removed])
    messages = raw["messages"]
    reply = next(m for m in messages if m.get("tool_call_id") == raw["tool_calls"][1]["tool_call_id"])
    messages.remove(reply)
    messages.insert(-3, reply)
    raw["tool_calls"].reverse()
    [plan] = _check(raw)
    row = plan.summary
    assert (row["call"], row["turn"], row["visible_from"]) == (4, 2, 4)
    assert row["later"] == [_later(1, 4, 5, "dropped", 2)]


@pytest.mark.parametrize("first", [True, False])
@pytest.mark.parametrize("change", ["echo", "id", "name", "body", "saved", "image", "status", "return_code"])
def test_each_control_must_meet_the_same_binding_requirements_as_the_failure(first, change):
    raw = _raw([_service()], [_table("services", _REPAIRED, count=1)])
    reply = raw["messages"][3 if first else 5]
    saved = raw["tool_calls"][0 if first else 1]["result"]
    if change == "echo":
        reply["content"] = reply["content"].split("\n", 1)[1]
    elif change == "id":
        reply["content"] = reply["content"].replace(reply["tool_call_id"], "wrong", 1)
    elif change == "name":
        del reply["name"]
    elif change == "body":
        saved["data"] += " "
    elif change == "saved":
        saved["params"]["columns"] = _NAME
    elif change == "image":
        reply["images"] = [PRIVATE]
    elif change == "status":
        saved["status"] = "error"
    elif change == "return_code":
        saved["return_code"] = False
    plans = _check(raw)
    if first:
        assert not plans
    else:
        [plan] = plans
        assert not plan.summary["later"]


@pytest.mark.parametrize("damage", ["compressed", "missing", "premature"])
def test_no_proposals_from_an_incomplete_history(damage):
    raw = _raw([_service()], [_table("services", _REDUCED, count=1)])
    if damage == "compressed":
        raw["num_compactions"] = 1
    elif damage == "missing":
        raw["messages"].pop(5)
    else:
        raw["messages"][4], raw["messages"][5] = raw["messages"][5], raw["messages"][4]
    assert not _check(raw)


def test_each_parallel_problem_keeps_its_own_controls_in_visibility_order():
    label = _table("endpointslices", f"{_NAME},{_LABEL}", error=_LABEL_ERROR)
    repaired = _table("services", _REPAIRED, count=1)
    reduced = _table("services", _REDUCED, count=2)
    other = _table("endpointslices", _NAME, count=3)
    raw = _raw([_service(), label], [repaired], [reduced, other], [_table("pods", _NAME, count=1)])
    messages = raw["messages"]
    late = next(m for m in messages if m.get("tool_call_id") == raw["tool_calls"][2]["tool_call_id"])
    messages.remove(late)
    messages.insert(-1, late)
    raw["tool_calls"].reverse()
    label_plan, service_plan = _check(raw)
    assert label_plan.summary["call"] == 5 and label_plan.summary["later"] == [_later(2, 3, 4, "dropped", 3)]
    assert service_plan.summary["call"] == 6
    assert service_plan.summary["later"] == [_later(3, 3, 4, "dropped", 2), _later(4, 2, 5, "repaired")]


@pytest.mark.parametrize(
    "extra", [",P2:[.spec.ports[].port]", ",A2:[.spec.selector.app]", ",LONG:." + "a" * 4096]
)
def test_ambiguous_or_overlong_projections_do_not_produce_partial_drafts(extra):
    assert not _check(_raw([_table("services", _SERVICES + extra, error=_SERVICE_ERROR)]))
