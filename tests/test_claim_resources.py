"""Resource names in the final object field are not a test of causal agreement."""

import json
from copy import deepcopy

import pytest
from test_trajectory_review import log_trace

from scripts import claim_resources as cli
from triage import claim_resources as cr

APP = "shippingservice"
POD = APP + "-abc12def-456ab"
OTHER = APP + "-abc12def-456cd"
SVC = f"boutique/Service/{APP}"
DEPLOY = f"boutique/deployment/{APP}"
REF = f"boutique/pod/{POD}"


def sample(root=SVC, exclusion=DEPLOY, *, pods=(POD,), namespace="boutique"):
    raw = log_trace([("success", {"pod_name": pod, "namespace": namespace}, "private content") for pod in pods])
    data = {
        "root_causes": [{"object": root, "mechanism": "config", "cause": "private-root", "role": "primary"}],
        "not_causes": [{"object": exclusion, "why": "private-reason"}],
        "unexplained": [],
    }
    raw["result"] = raw["messages"][-1]["content"] = json.dumps(data)
    return raw


def _inspect(raw):
    before = deepcopy(raw)
    view = cr.inspect(raw)
    assert raw == before
    text = json.dumps(view, allow_nan=False)
    for private in (POD, OTHER, "private", "abc12def", "boutique/", "tool_call_id"):
        assert private not in text
    return view


def _pair(raw):
    view = _inspect(raw)
    assert view["state"] == "ready"
    [row] = view["pairs"]
    assert row["service"] == APP
    assert row["root"]["id"] == "root_causes.0" and row["exclusion"]["id"] == "not_causes.0"
    return row


@pytest.mark.parametrize(
    "left,right,a,b",
    [
        (SVC, DEPLOY, "service", "deployment"),
        (SVC, REF, "service", "pod"),
        (REF, SVC, "pod", "service"),
        (DEPLOY, REF, "deployment", "pod"),
        (DEPLOY, "boutique/statefulset/" + APP, "deployment", "statefulset"),
    ],
)
def test_kinds_are_distinct_even_when_a_service_name_is_the_same(left, right, a, b):
    pair = _pair(sample(left, right))
    assert pair["relation"] == "different_kind"
    assert pair["root"] == {
        "kind": a,
        "id": "root_causes.0",
        "mechanism": "config",
        "role": "primary",
        "qualified_text": False,
    }
    assert pair["exclusion"]["kind"] == b


@pytest.mark.parametrize("tail", ["", " (private)", "（private）", " 和 Pod " + POD, " CPU/private"])
def test_reference_is_only_the_leading_name_and_suffix_is_signaled(tail):
    row = _pair(sample(REF, REF + tail))
    assert row["relation"] == "same_reference"
    assert row["exclusion"]["qualified_text"] == bool(tail)


@pytest.mark.parametrize(
    "obj",
    [
        APP,
        "Service/" + APP,
        "elsewhere/service/" + APP,
        "boutique/service/" + APP + "-external",
        "boutique/pod/" + APP,
        "boutique/pod/" + OTHER,
        SVC + "/private",
        SVC + "\nprivate",
        "prefix " + SVC,
        "boutique/deploy/" + APP,
    ],
)
def test_unverified_kind_name_or_scope_never_promoted_by_string_overlap(obj):
    row = _pair(sample(exclusion=obj))
    assert row["relation"] == "unresolved" and row["exclusion"]["kind"] == "unresolved"


def test_same_deployment_prefix_is_not_the_same_pod():
    assert _pair(sample(REF, "boutique/pod/" + OTHER, pods=(POD, OTHER)))["relation"] == "different_name"
    assert _pair(sample(REF, REF, namespace="elsewhere"))["relation"] == "unresolved"


def test_conflicting_or_failed_lookup_cannot_establish_the_pod_reference():
    raw = sample(REF, REF)
    raw["tool_calls"][0]["result"]["data"] = "different"
    assert _pair(raw)["relation"] == "unresolved"
    raw = sample(REF, REF)
    raw["tool_calls"][0]["result"]["status"] = "error"
    assert _pair(raw)["relation"] == "unresolved"


def test_multiple_objects_are_not_collapsed_to_one_cause_or_exclusion():
    raw = sample("shippingservice, paymentservice", "shippingservice and paymentservice")
    view = _inspect(raw)
    assert {p["service"] for p in view["pairs"]} == {APP, "paymentservice"}
    assert all(p["root"]["kind"] == p["exclusion"]["kind"] == "group" for p in view["pairs"])
    s = cr.cohort({"a": view, "b": _inspect(sample(exclusion="paymentservice"))})
    assert s["pairs"] == 2 and s["with_overlap"] == 1
    assert s["relations"] == {"unresolved": 2}


@pytest.mark.parametrize("defect", ["tail", "answer_mismatch", "no_calls", "record_only"])
def test_invalid_final_or_history_abstains(defect):
    raw = sample()
    if defect == "tail":
        raw["result"] = raw["messages"][-1]["content"] = raw["result"] + " private-tail"
    elif defect == "answer_mismatch":
        raw["result"] = "{}"
    elif defect == "no_calls":
        raw["tool_calls"] = []
    else:
        raw["record_only"] = True
    assert _inspect(raw) == {"state": "abstain", "pairs": []}


def test_cli_requires_exact_run_option_and_keeps_output_local(tmp_path, monkeypatch, capsys):
    monkeypatch.setattr(cli.trajectory_cost, "DEFAULT", tmp_path)
    path = tmp_path / "FL02-r1.json"
    path.write_text(json.dumps(sample()), encoding="utf8")
    before = path.read_bytes()
    cli.main(["--run", path.stem, "--json"])
    assert json.loads(capsys.readouterr().out)["summary"]["relations"] == {"different_kind": 1}
    cli.main(["--run", path.stem])
    text = capsys.readouterr().out
    assert "资源类型不同" in text and "Service" in text and "Deployment" in text and "private" not in text
    assert path.read_bytes() == before
    with pytest.raises(ValueError):
        cli.collect("../FL02-r1")
