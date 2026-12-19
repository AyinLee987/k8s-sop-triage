"""Public get_service opt-in: one already-fetched list, not a new source of health claims."""

import json
from collections import Counter
from copy import deepcopy

import pytest
from pod_reference_handoff import (
    LABEL,
    NAME,
    NS,
    PUBLIC,
    SERVICE_UID,
    inputs,
    tools_for,
)

from triage import endpoint_readiness
from triage.agents import sop_steps
from triage.endpoint_readiness import POD_UID_COUNT as FIELD


def _size(item):
    return len(json.dumps(item, ensure_ascii=False))


def _read(svc, data, *, count=True, limit=6000):
    tools = tools_for(svc, data, count_pod_refs=count, max_chars=limit)
    result = tools.dispatch("get_service", {"name": NAME})
    assert tools.budget.tool_calls == 1 and len(tools.runner.calls) == 2
    assert tools.trace.events[-1]["chars"] <= limit
    return result


@pytest.mark.parametrize("world,n", [("single", 192), ("dual", 96)])
@pytest.mark.parametrize("shape", ["kubectl", "api", "inferred"])
@pytest.mark.parametrize("reverse", [False, True])
def test_summary_and_full_list_have_identical_original_evidence_and_reference_count(world, n, shape, reverse):
    svc, data = inputs(world)
    if shape == "kubectl":
        data.update(kind="List", apiVersion="v1")
    if shape == "inferred":
        for item in data["items"]:
            del item["kind"], item["apiVersion"]
    if reverse:
        data["items"].reverse()
        for item in data["items"]:
            item["endpoints"].reverse()
    for limit in (6000, 20000):
        original = _read(svc, data, count=False, limit=limit)
        result = _read(svc, data, limit=limit)
        assert result == {**original, FIELD: n}
        assert _size(result) <= limit
        assert SERVICE_UID not in repr(result) and "ea44a04e" not in repr(result)
        if limit == 6000:
            assert original == PUBLIC and result["ready_endpoint_entries"] == 192
        else:
            assert len(result["ready_endpoints"]) == 192
        assert sop_steps._service_check(result, "api") == sop_steps._service_check(original, "api")


@pytest.mark.parametrize("world", ["single", "dual"])
def test_exact_limit_and_one_less_never_displace_names_or_service_fields(world):
    svc, data = inputs(world)
    for cap in (6000, 20000):
        base = _read(svc, data, count=False, limit=cap)
        richer = _read(svc, data, limit=cap)
        assert _read(svc, data, limit=_size(richer)) == richer
        assert _read(svc, data, limit=_size(richer) - 1) == base
        assert _read(svc, data, limit=_size(base)) == base
        below = _size(base) - 1
        reduced = _read(svc, data, limit=below)
        reduced.pop(FIELD, None)
        assert reduced == _read(svc, data, count=False, limit=below)
    assert _read(svc, data, limit=_size(PUBLIC) - 1)["truncated"]


def _small():
    svc, data = inputs("dual")
    for item in data["items"]:
        item["endpoints"] = item["endpoints"][:2]
    return svc, data


def test_repeat_isolated_from_mutations_of_both_copies_and_extra_arg_not_exposed():
    svc, data = _small()
    tools = tools_for(svc, data, count_pod_refs=True)
    assert tools.dispatch("get_service", {"name": NAME, "count_pod_refs": True})["error"] == "bad_arguments"
    assert not tools.runner.calls
    first = tools.get_service(NAME)
    before = deepcopy(first)
    assert before[FIELD] == 2
    first["ready_endpoints"].clear()
    first[FIELD] = 0
    second = tools.get_service(NAME)
    assert second.pop("note") and second == before
    second["selector"].clear()
    third = tools.get_service(NAME)
    assert third.pop("note") and third == before
    assert tools.budget.tool_calls == 1 and tools.budget.duplicate_calls == 2 and len(tools.runner.calls) == 2
    assert FIELD not in repr(tools.trace.events) and SERVICE_UID not in repr(tools.trace.events)


def test_repeat_note_takes_precedence_over_supplement_at_character_limit():
    svc, data = inputs("dual")
    tools = tools_for(svc, data, count_pod_refs=True)
    tools.get_service(NAME)
    ceiling = _size(tools.get_service(NAME)) - 1
    tools = tools_for(svc, data, count_pod_refs=True, max_chars=ceiling)
    assert tools.get_service(NAME)[FIELD] == 96
    replay = tools.get_service(NAME)
    assert replay.get("note") and FIELD not in replay and _size(replay) <= ceiling
    assert replay.pop("note") and replay == PUBLIC


@pytest.mark.parametrize("option", [None, 1, 0, "yes"])
def test_count_option_must_be_explicit_boolean(option):
    with pytest.raises(TypeError):
        tools_for(*_small(), count_pod_refs=option)


def test_no_owned_slices_is_unknown_but_zero_ready_in_an_owned_slice_is_zero():
    svc, data = _small()
    for item in data["items"]:
        for ep in item["endpoints"]:
            ep["conditions"]["ready"] = False
            del ep["targetRef"]
    assert _read(svc, data)[FIELD] == 0
    data["items"] = []
    assert FIELD not in _read(svc, data)


def test_identical_pod_in_more_than_one_slice_never_counts_twice():
    svc, data = _small()
    clone = deepcopy(data["items"][0])
    clone["metadata"].update(name="copy-1", uid="copy-uid")
    data["items"].append(clone)
    assert len(_read(svc, data)["ready_endpoints"]) == 6
    assert _read(svc, data)[FIELD] == 2


@pytest.mark.parametrize(
    "change",
    [
        "service_uid",
        "service_version",
        "publish",
        "partial",
        "remaining",
        "duplicate_slice",
        "generic_untyped",
        "old_owner",
        "wrong_owner",
        "no_owner",
        "two_owners",
        "controller",
        "owner_type",
        "slice_label",
        "slice_kind",
        "namespace",
        "slice_uid",
        "slice_id_collision",
        "slice_name_collision",
        "wrong_family",
        "bad_address",
        "missing_address",
        "missing_ref",
        "other_kind",
        "other_namespace",
        "other_api",
        "bad_name",
        "missing_uid",
        "blank_uid",
        "bad_uid",
        "service_as_pod",
        "slice_as_pod",
        "name_alias",
        "uid_alias",
        "unknown_ready",
        "ready_type",
    ],
)
def test_no_partial_count_on_ambiguous_or_out_of_scope_evidence(change):
    svc, data = _small()
    one, two = data["items"]
    meta = two["metadata"]
    owner = meta["ownerReferences"][0]
    member = two["endpoints"][-1]
    pod = member["targetRef"]
    patches = {
        "service_uid": lambda: svc["metadata"].pop("uid"),
        "service_version": lambda: svc.pop("apiVersion"),
        "publish": lambda: svc["spec"].update(publishNotReadyAddresses=True),
        "partial": lambda: data["metadata"].update({"continue": "more"}),
        "remaining": lambda: data["metadata"].update(remainingItemCount=1),
        "duplicate_slice": lambda: data["items"].append(deepcopy(one)),
        "generic_untyped": lambda: (data.update(kind="List", apiVersion="v1"), two.pop("kind")),
        "old_owner": lambda: owner.update(uid="old"),
        "wrong_owner": lambda: owner.update(name="other"),
        "no_owner": lambda: meta.pop("ownerReferences"),
        "two_owners": lambda: meta["ownerReferences"].append(deepcopy(owner)),
        "controller": lambda: owner.update(controller=1),
        "owner_type": lambda: owner.update(kind="Deployment"),
        "slice_label": lambda: meta["labels"].update({LABEL: "other"}),
        "slice_kind": lambda: two.update(kind="Pod"),
        "namespace": lambda: meta.update(namespace="elsewhere"),
        "slice_uid": lambda: meta.pop("uid"),
        "slice_id_collision": lambda: meta.update(uid=one["metadata"]["uid"]),
        "slice_name_collision": lambda: meta.update(name=one["metadata"]["name"]),
        "wrong_family": lambda: two.update(addressType="IPv4"),
        "bad_address": lambda: member.update(addresses=["unknown"]),
        "missing_address": lambda: member.pop("addresses"),
        "missing_ref": lambda: member.pop("targetRef"),
        "other_kind": lambda: pod.update(kind="Node"),
        "other_namespace": lambda: pod.update(namespace="another"),
        "other_api": lambda: pod.update(apiVersion="apps/v1"),
        "bad_name": lambda: pod.update(name="bad name"),
        "missing_uid": lambda: pod.pop("uid"),
        "blank_uid": lambda: pod.update(uid=""),
        "bad_uid": lambda: pod.update(uid=["fake"]),
        "service_as_pod": lambda: pod.update(uid=SERVICE_UID),
        "slice_as_pod": lambda: pod.update(uid=one["metadata"]["uid"]),
        "name_alias": lambda: pod.update(name="other"),
        "uid_alias": lambda: pod.update(uid="new"),
        "unknown_ready": lambda: member["conditions"].pop("ready"),
        "ready_type": lambda: member["conditions"].update(ready=1),
    }
    patches[change]()
    assert endpoint_readiness.distinct_ready_pod_refs(svc, data, NS) is None
    assert _read(svc, data) == _read(svc, data, count=False)


@pytest.mark.parametrize("room", [0, 1, 13, 14, 30, 32, 33])
def test_tight_cached_read_preserves_original_evidence_and_duplicate_trace(room):
    limit = _size(PUBLIC) + room
    tools = tools_for(*inputs("dual"), count_pod_refs=True, max_chars=limit)
    assert tools.get_service(NAME) == PUBLIC
    second = tools.get_service(NAME)
    assert _size(second) <= limit
    note = second.pop("note", None)
    assert bool(note) == (limit >= _size({**PUBLIC, "note": "缓存"}))
    assert second == PUBLIC and tools.trace.events[-1]["duplicate"] is True
    assert tools.budget.duplicate_calls == 1 and tools.budget.tool_calls == 1


@pytest.mark.parametrize("length", [63, 64, 253, 254])
def test_api_pod_name_subdomain_length_is_checked_as_a_whole(length):
    svc, data = _small()
    for item in data["items"]:
        item["endpoints"][0]["targetRef"]["name"] = "p" * length
    count = _read(svc, data).get(FIELD)
    assert count == (2 if length <= 253 else None)


@pytest.mark.parametrize("world", ["single", "dual"])
@pytest.mark.parametrize("state", ["healthy", "redis_target_port", "client_only"])
def test_existing_rule_diagnosis_and_read_set_unchanged_when_count_is_visible(state, world):
    import sop_service_replay as sop

    from triage.agents import RuleBaselineAgent
    from triage.budget import Budget
    from triage.kube import FakeRunner, KubeResult
    from triage.tools import ReadOnlyTools

    _, data = inputs(world)
    for item in data["items"]:
        meta = item["metadata"]
        meta["namespace"] = sop.NS
        meta["labels"][LABEL] = "redis"
        meta["ownerReferences"][0]["name"] = "redis"
        item["ports"] = [{"name": "redis", "port": 6379, "protocol": "TCP"}]
        for member in item["endpoints"]:
            ref = member["targetRef"]
            ref.update(namespace=sop.NS, name=ref["name"].replace("checkout", "redis"))

    def observe(enabled):
        original = sop.tools_for(state, "plain").runner

        def handle(args):
            if "service" in args and "redis" in args:
                service = json.loads(original.run(args).stdout)
                service.update(apiVersion="v1")
                service["metadata"].update(uid=SERVICE_UID, namespace=sop.NS)
                return KubeResult(True, json.dumps(service))
            if "endpointslices" in args and LABEL + "=redis" in args:
                return KubeResult(True, json.dumps(data))
            return original.run(args)

        tools = ReadOnlyTools(FakeRunner(handle), sop.NS, Budget(), count_pod_refs=enabled)
        diagnosis = RuleBaselineAgent().diagnose("check", sop.NS, tools).diagnosis.to_dict()
        # Check the actual bounded reply, not just the presence of the request.
        counts = [r.get(FIELD) for r in tools._cache.values() if "ready_endpoint_entries" in r]
        assert counts == ([192 if world == "single" else 96] if enabled else [None])
        return diagnosis, tools.budget.tool_calls, Counter(tuple(a) for a in tools.runner.calls)

    assert observe(True) == observe(False)
