"""Synthetic dispatcher and archived replies, independent of Holmes and Pydantic."""

import json
from concurrent.futures import ThreadPoolExecutor
from copy import deepcopy
from types import SimpleNamespace

import pytest
from test_endpoint_query import ADDRESS as ADDRESSES
from test_endpoint_query import (
    ARRAY,
    BAD_IP,
    EMPTY,
    IP,
    ITERATE,
    OK,
    PRIVATE,
    RAW,
    REQUIRED,
    history,
    query,
)

from triage import endpoint_feedback as feedback
from triage import endpoint_query, query_review, tool_evidence, trajectory

TOOL = "kubernetes_jq_query"
META = "tool_call_metadata="
JOINT = ".items[]|{e:[.endpoints[]|{a:[.addresses[].ip],p:.ports}]}"
PARENT = RAW.replace("{e:", "{s:[.ports[]|.port],e:")
CASES = [
    (query(IP, err=BAD_IP), feedback.ADDRESS),
    (query(REQUIRED, err=ITERATE), feedback.PORTS),
    (query(RAW, EMPTY), feedback.PORTS),
    (query(ARRAY, [{"e": [{"p": []}]}]), feedback.PORTS),
    (query(PARENT, [{"s": [80, 443], **EMPTY[0]}]), feedback.VISIBLE),
    (query(ADDRESSES, OK), feedback.READY),
    (query(JOINT, err=BAD_IP), feedback.ADDRESS + " " + feedback.PORTS),
]


class Result:
    def __init__(self, status, params, data):
        self.status = SimpleNamespace(value=status)
        self.return_code = 0
        self.images = []
        self.error = None
        self.params = params
        self.data = data


class Call:
    model_fields = ("tool_call_id", "tool_name", "result")

    def __init__(self, tool_call_id, tool_name, result):
        self.tool_call_id = tool_call_id
        self.tool_name = tool_name
        self.result = result
        self.model_fields_set = set(self.model_fields)

    @classmethod
    def model_construct(cls, _fields_set, **kwargs):
        call = cls(**kwargs)
        assert call.model_fields_set == _fields_set
        return call

    def to_client_dict(self):
        result = {**vars(self.result), "status": self.result.status.value}
        return {"tool_call_id": self.tool_call_id, "tool_name": self.tool_name, "result": result}

    def to_llm_message(self, extra_metadata=None, supports_vision=True):
        params = {k: v for k, v in self.result.params.items() if v is not None}
        meta = dict(extra_metadata or {}, tool_name=self.tool_name, tool_call_id=self.tool_call_id)
        content = (
            f"Params used for the tool call: {json.dumps(params)}. "
            f"The tool call output follows on the next line.\n{META}{json.dumps(meta)}{self.result.data}"
        )
        return {
            "role": "tool",
            "name": self.tool_name,
            "tool_call_id": self.tool_call_id,
            "content": content,
        }


def pair(item, cid="same-id"):
    result = Result(**deepcopy(item["result"]))
    fn = SimpleNamespace(name=TOOL, arguments=json.dumps(result.params))
    return SimpleNamespace(id=cid, function=fn), Call(cid, TOOL, result)


def dispatch(call, request, *args, **kwargs):
    return call


def metadata(message):
    rest = message["content"].split("\n" + META, 1)[1]
    obj, end = json.JSONDecoder().raw_decode(rest)
    return obj, rest[end:]


@pytest.mark.parametrize("item,hint", CASES)
def test_only_the_verified_message_gets_a_fixed_hint_once(item, hint):
    req, call = pair(item)
    archive = deepcopy(call.to_client_dict())
    original = call.to_llm_message()
    previous = [{"synthetic": True}]
    inputs = deepcopy((req, previous))
    calls = []

    def invoke(self, tool_to_call, prior, **kwargs):
        calls.append((self, tool_to_call, prior, kwargs))
        return call

    wrapped = feedback.adapt(invoke, Call)
    assert wrapped._endpoint_feedback_mode == feedback.MODE
    tagged = wrapped(1, req, previous, tool_number=5)
    assert tagged is not call and tagged.result is call.result
    before, body = metadata(original)
    for vision in (False, True, False):
        msg = tagged.to_llm_message(supports_vision=vision)
        assert metadata(msg) == ({**before, feedback.KEY: hint}, body)
        assert msg["content"].count(feedback.KEY) == 1
        assert msg == call.to_llm_message({feedback.KEY: hint}, supports_vision=vision)
    for extra in ({"approval": PRIVATE}, {feedback.KEY: "reserved", "approved": False}):
        saved = deepcopy(extra)
        assert tagged.to_llm_message(extra) == call.to_llm_message(extra)
        assert extra == saved
    assert all(s not in hint for s in (req.id, PRIVATE, "boutique", "jq expression failed", ".items[]"))
    assert calls == [(1, req, previous, {"tool_number": 5})]
    assert (req, previous) == inputs
    assert call.to_llm_message() == original
    assert call.to_client_dict() == archive == tagged.to_client_dict()


def test_same_id_across_parallel_invocations_has_no_shared_hint():
    wrapped = feedback.adapt(dispatch, Call)

    def run(case):
        req, call = pair(case[0])
        return wrapped(call, req)

    cases = CASES * 8
    with ThreadPoolExecutor(max_workers=8) as pool:
        tagged = list(pool.map(run, cases))
    for result, (_, expected) in reversed(list(zip(tagged, cases, strict=True))):
        assert metadata(result.to_llm_message())[0][feedback.KEY] == expected


@pytest.mark.parametrize("cid", ["  \t", True, 1])
def test_matching_ids_must_still_identify_a_linkable_call(cid):
    req, call = pair(CASES[0][0], cid)
    assert feedback.adapt(dispatch, Call)(call, req) is call


def test_dispatch_error_is_propagated_without_retry():
    req, _ = pair(CASES[0][0])
    attempts = []

    def fail(self, tool_to_call):
        attempts.append(tool_to_call)
        raise RuntimeError("synthetic dispatch failure")

    with pytest.raises(RuntimeError, match="synthetic dispatch failure"):
        feedback.adapt(fail, Call)(None, tool_to_call=req)
    assert attempts == [req]


@pytest.mark.parametrize(
    "change",
    [
        "request_id",
        "missing_id",
        "request_name",
        "result_name",
        "error",
        "status",
        "code",
        "bool_code",
        "image",
        "scope",
        "duplicate_key",
        "body",
        "too_long",
    ],
)
def test_ineligible_invocation_returns_original_call(change):
    req, call = pair(CASES[0][0])
    result = call.result
    if change == "request_id":
        req.id = "other"
    elif change == "missing_id":
        req.id = call.tool_call_id = ""
    elif change == "request_name":
        req.function.name = "other"
    elif change == "result_name":
        call.tool_name = "other"
    elif change == "error":
        result.error = PRIVATE
    elif change == "status":
        result.status.value = "error"
    elif change in ("code", "bool_code"):
        result.return_code = 1 if change == "code" else False
    elif change == "image":
        result.images = [PRIVATE]
    elif change == "scope":
        result.params["namespace"] = "other"
    elif change == "duplicate_key":
        req.function.arguments = '{"kind":"endpointslices",' + req.function.arguments[1:]
    elif change == "body":
        result.data = result.data[:-1]
    else:
        result.data += " " * 131072
    assert feedback.adapt(dispatch, Call)(call, req) is call


@pytest.mark.parametrize(
    "item",
    [
        query(IP),
        query(IP, err=ITERATE),
        query(RAW, [{"e": [{"p": []}]}]),
        query(IP, err=BAD_IP, version="v1"),
        query(IP, err=BAD_IP, kind="endpoints"),
        query(IP, err=BAD_IP, notes=["partial"]),
        query(".items[] | .ports", err=BAD_IP),
    ],
)
def test_no_hint_from_an_unrelated_error_or_projection(item):
    req, call = pair(item)
    assert feedback.adapt(dispatch, Call)(call, req) is call


@pytest.mark.parametrize(
    "change", ["id", "name", "role", "bare", "clipped", "echo", "approval", "existing_hint"]
)
def test_verify_the_actual_serializer_before_cloning(change):
    req, call = pair(CASES[0][0])
    msg = call.to_llm_message()
    if change in ("id", "name", "role"):
        msg["tool_call_id" if change == "id" else change] = "other"
    elif change == "bare":
        msg["content"] = call.result.data
    elif change == "clipped":
        msg["content"] = msg["content"][:-1]
    elif change == "echo":
        msg["content"] = msg["content"].replace("boutique", "other", 1)
    elif change == "existing_hint":
        msg = call.to_llm_message({feedback.KEY: feedback.READY})
    else:
        msg = call.to_llm_message({"approval": PRIVATE})
    call.to_llm_message = lambda: msg
    assert feedback.adapt(dispatch, Call)(call, req) is call


@pytest.mark.parametrize(
    "failure",
    [
        {"status": "error"},
        {"status": "no_data"},
        {"status": None},
        {"error": PRIVATE},
        {"error": 0},
        {"return_code": 1},
        {"return_code": False},
    ],
)
def test_visible_failure_blocks_hint_at_preparation_and_render(monkeypatch, failure):
    req, call = pair(CASES[0][0])
    tagged = feedback.adapt(dispatch, Call)(call, req)
    native = Call.to_llm_message

    def render(self, extra_metadata=None, supports_vision=True):
        assert extra_metadata is None
        return {**native(self, extra_metadata, supports_vision), **failure}

    monkeypatch.setattr(Call, "to_llm_message", render)
    assert feedback.adapt(dispatch, Call)(call, req) is call
    assert tagged.to_llm_message() == call.to_llm_message()


@pytest.mark.parametrize(
    "change",
    [
        "role",
        "name",
        "tool_call_id",
        "status",
        "error",
        "return_code",
        "drop",
        "extra",
        "nested",
        "echo",
        "newline",
        "body",
        "metadata_id",
        "metadata_tool",
        "metadata_extra",
        "missing_hint",
        "wrong_hint",
        "duplicate_hint",
        "malformed",
        "bad_unicode",
        "no_message",
    ],
)
def test_hint_serializer_must_preserve_every_other_field(monkeypatch, change):
    req, call = pair(CASES[0][0])
    native = Call.to_llm_message
    shared = {}

    def render(self, extra_metadata=None, supports_vision=True):
        # Reuse a message object, so a failed second render must still return the first reply.
        shared.clear()
        shared.update(native(self, extra_metadata, supports_vision))
        shared.update(
            status="success", error=False, return_code=0, context={"approved": [True]}
        )
        if not extra_metadata:
            return shared
        if change in ("role", "name", "tool_call_id", "status", "error", "return_code"):
            shared[change] = {"status": "error", "return_code": False}.get(change, "changed")
        elif change == "drop":
            del shared["error"]
        elif change == "extra":
            shared["extra"] = PRIVATE
        elif change == "nested":
            shared["context"]["approved"][0] = 1
        elif change == "echo":
            shared["content"] = shared["content"].replace("{", "{ ", 1)
        elif change == "newline":
            shared["content"] = shared["content"].replace("\n", "\r\n", 1)
        elif change == "body":
            shared["content"] += " "
        elif change == "bad_unicode":
            shared["content"] += "\ud800"
        elif change == "no_message":
            return None
        else:
            meta, body = metadata(shared)
            prefix = shared["content"].split("\n" + META, 1)[0] + "\n" + META
            if change == "metadata_id":
                meta["tool_call_id"] = "other"
            elif change == "metadata_tool":
                meta["tool_name"] = "other"
            elif change == "metadata_extra":
                meta["approval"] = PRIVATE
            elif change == "missing_hint":
                del meta[feedback.KEY]
            elif change == "wrong_hint":
                meta[feedback.KEY] = feedback.READY
            header = json.dumps(meta, sort_keys=True)
            if change == "duplicate_hint":
                header = header[:-1] + f',"{feedback.KEY}":{json.dumps(feedback.ADDRESS)}}}'
            elif change == "malformed":
                header = "{"
            shared["content"] = prefix + header + body
        return shared

    monkeypatch.setattr(Call, "to_llm_message", render)
    original = deepcopy(call.to_llm_message())
    tagged = feedback.adapt(dispatch, Call)(call, req)
    assert tagged is not call
    assert tagged.to_llm_message() == original


def test_explicit_success_and_existing_message_fields_are_preserved(monkeypatch):
    req, call = pair(CASES[0][0])
    native = Call.to_llm_message

    def render(self, extra_metadata=None, supports_vision=True):
        msg = native(self, extra_metadata, supports_vision)
        return dict(msg, status="success", return_code=0, error=False, context={"approved": [True]})

    monkeypatch.setattr(Call, "to_llm_message", render)
    tagged = feedback.adapt(dispatch, Call)(call, req)
    assert tagged.to_llm_message() == call.to_llm_message({feedback.KEY: feedback.ADDRESS})


@pytest.mark.parametrize("change", ["body", "error", "id", "images", "params"])
def test_no_stale_hint_if_call_changes_before_render(change):
    req, call = pair(CASES[0][0])
    tagged = feedback.adapt(dispatch, Call)(call, req)
    assert feedback.KEY in metadata(tagged.to_llm_message())[0]
    if change == "body":
        tagged.result.data += " "
    elif change == "error":
        tagged.result.error = PRIVATE
    elif change == "id":
        tagged.tool_call_id = "changed"
    elif change == "images":
        tagged.result.images.append(PRIVATE)
    else:
        tagged.result.params["jq_expr"] = ADDRESSES
    assert feedback.KEY not in metadata(tagged.to_llm_message())[0]


def archived(*items):
    raw = history(*([deepcopy(item)] for item in items))
    raw["endpoint_feedback_mode"] = feedback.MODE
    for i, item in enumerate(items):
        req, call = pair(item, raw["tool_calls"][i]["tool_call_id"])
        tagged = feedback.adapt(dispatch, Call)(call, req)
        raw["tool_calls"][i] = tagged.to_client_dict()
        raw["messages"][3 + 2 * i].update(tagged.to_llm_message())
    return raw


def test_offline_replay_preserves_verified_observations_and_later_pairing():
    items = [
        query(IP, err=BAD_IP),
        query(ADDRESSES, OK),
        query(RAW, EMPTY),
        query(".items[]|.metadata.name"),
    ]
    original = history(*([item] for item in items))
    raw = archived(*items)
    saved = deepcopy(raw)
    trace = trajectory.review(raw)
    assert trace == trajectory.review(original)
    rows = query_review.assess(raw, trace)
    assert rows == query_review.assess(original, trace)
    assert [r["category"] for r in rows] == ["jq_index", "nonempty", "nonempty", "empty"]
    assert rows[0]["comparison"]["call"] == 2
    evidence = endpoint_query.assess(raw, trace)
    assert evidence == endpoint_query.assess(original, trace)
    assert evidence[0]["later"] == {"call": 2, "visible_from": 3, "addresses": 1}
    assert raw == saved


@pytest.mark.parametrize(
    "change",
    [
        "no_mode",
        "wrong_mode",
        "missing_hint",
        "wrong_hint",
        "extra",
        "duplicate",
        "moved",
        "replay",
        "wrong_error",
        "archive_only",
        "images",
        "leading_space",
        "trailing_space",
        "params",
        "omitted_echo",
        "forged_ordinary",
    ],
)
def test_never_credit_unbound_metadata_on_replay(change):
    first = query(IP, err=BAD_IP)
    if change == "forged_ordinary":
        first = query(".items[]|.metadata.name")
    raw = archived(first, query(ADDRESSES, OK))
    msg = raw["messages"][3]
    result = raw["tool_calls"][0]["result"]
    meta, body = metadata(msg)
    prefix = msg["content"].split("\n" + META, 1)[0] + "\n" + META
    if change == "no_mode":
        del raw["endpoint_feedback_mode"]
    elif change == "wrong_mode":
        raw["endpoint_feedback_mode"] = "foreign"
    elif change == "missing_hint":
        del meta[feedback.KEY]
    elif change == "wrong_hint":
        meta[feedback.KEY] = feedback.READY
    elif change == "extra":
        meta["approval"] = PRIVATE
    elif change == "moved":
        meta["tool_call_id"] = raw["tool_calls"][1]["tool_call_id"]
    elif change == "wrong_error":
        body = result["data"] = query(IP, err=ITERATE)["result"]["data"]
    elif change == "archive_only":
        result["data"] = query(IP, err=ITERATE)["result"]["data"]
    elif change == "images":
        result["images"] = [PRIVATE]
    elif change == "leading_space":
        body = " " + body
    elif change == "trailing_space":
        body += " "
    elif change == "params":
        result["params"]["namespace"] = "other"
    elif change == "omitted_echo":
        prefix = META
    elif change == "forged_ordinary":
        meta[feedback.KEY] = feedback.ADDRESS
    header = json.dumps(meta)
    if change == "duplicate":
        header = header[:-1] + f',"{feedback.KEY}":{json.dumps(feedback.ADDRESS)}}}'
    msg["content"] = prefix + header + body
    if change == "replay":
        msg["content"] = raw["messages"][5]["content"]
    trace = trajectory.review(raw)
    row = query_review.assess(raw, trace)[0]
    assert row["category"] == "unknown" and "comparison" not in row
    assert not any(r["call"] == 1 for r in endpoint_query.assess(raw, trace))


def test_extra_metadata_only_accepted_for_exact_expected_jq_hint():
    req, call = pair(CASES[0][0])
    msg = call.to_llm_message({feedback.KEY: feedback.ADDRESS})["content"]
    args = (msg, call.result.params, req.id, TOOL)
    assert tool_evidence.unpack(*args, endpoint_hint=feedback.ADDRESS) == (None, call.result.data)
    for hint in (None, "", True, feedback.PORTS):
        assert tool_evidence.unpack(*args, endpoint_hint=hint)[0] == "header"
    call.tool_name = "fetch_pod_logs"
    call.result.params = {"pod_name": "synthetic"}
    other = call.to_llm_message({feedback.KEY: feedback.ADDRESS})["content"]
    args = (other, call.result.params, req.id, call.tool_name)
    assert tool_evidence.unpack(*args, endpoint_hint=feedback.ADDRESS)[0] == "header"


def test_changed_later_hint_can_never_support_an_earlier_comparison():
    raw = archived(query(IP, err=BAD_IP), query(ADDRESSES, OK))
    msg = raw["messages"][5]
    msg["content"] = msg["content"].replace(feedback.READY, feedback.ADDRESS)
    trace = trajectory.review(raw)
    first, later = query_review.assess(raw, trace)
    assert first["category"] == "jq_index" and "comparison" not in first
    assert later["category"] == "unknown"
    (original,) = endpoint_query.assess(raw, trace)
    assert original["issue"] == "address_index" and "later" not in original
