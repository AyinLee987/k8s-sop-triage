"""Only one private cause span may change. A second write reference blocks the preview."""

import json
from copy import deepcopy

import pytest
from test_cart_write_timing import _POST, decision, entry, front

from triage import cart_claim, cart_write_timing, holmes_io
from triage import cart_write_qualification as qualification

_TICKS = chr(96) * 3
_GROUP = "每个 gRPC 调用（GetCart/EmptyCart，含 AddItem 操作）稳定多出约 280–340ms"
_TAIL = "；还需根据下单的每次调用逐一核实"
_CAUSE = "cartservice " + _GROUP + _TAIL


def scenario(*, cause=_CAUSE, ascii_only=False, pre="另查每次调用的 280–340ms", other=None):
    draft = decision(cause=cause)
    report = json.loads(draft["content"])
    report["explanation"] = "私有说明 🌦️ 280–340ms"
    report["root_causes"].insert(
        0,
        {
            "object": "frontend",
            "cause": '保留 "原文" 🌦️',
            "role": "secondary",
            "mechanism": "unknown",
            "evidence": [],
        },
    )
    if other:
        report["root_causes"][1].update(other)
    data = json.dumps(report, ensure_ascii=ascii_only, indent=2)
    data = data.replace('"cause":', '"ca\\u0075se":')
    if pre is not None:
        data = "  \r\n" + pre + "\r\n" + _TICKS + "json\r\n" + data + "\r\n" + _TICKS + "\r\n"
    draft.update(content=data, reasoning_content="secret-reasoning")
    return [*entry(), *front()], draft


@pytest.mark.parametrize("ascii_only", [True, False])
@pytest.mark.parametrize("pre", [None, "", "每次 RPC 调用仍需核对", "🌦️ 另有 280～340 毫秒的推断"])
@pytest.mark.parametrize(
    "cause",
    [
        _CAUSE,
        "购物车服务每次调用(GetCart、AddItem、EmptyCart)增加约 80~210 毫秒",
        "每次 RPC 调用（GetCart、EmptyCart、含 AddItemAsync）均增加 160 至 220ms。",
    ],
)
def test_change_is_idempotent_and_keeps_unchanged_surroundings_byte_for_byte(pre, ascii_only, cause):
    history, pending = scenario(ascii_only=ascii_only, pre=pre, cause=cause)
    saved = deepcopy((history, pending))
    result = qualification.preview(history, pending)
    assert result and result.summary["state"] == "review_only"
    assert result.summary["field"] == "root_causes.1.cause"
    assert not hasattr(result, "message") and "secret-reasoning" not in result.content
    assert all(
        k not in repr(result)
        for k in ("私有", "cartservice", "frontend", "原文", "secret", "AddItem", "280–340")
    )
    after = {"role": "assistant", "content": result.content}
    assert qualification.preview(history, after) is None and cart_write_timing.review(history, after) is None
    note = cart_claim._report(after)
    assert (
        "待核假设" in note["root_causes"][1]["cause"] and "无法确定加购耗时" in note["root_causes"][1]["cause"]
    )
    if cause == _CAUSE:
        assert note["root_causes"][1]["cause"].endswith(_TAIL)
        assert "280–340ms" in note["root_causes"][1]["cause"]
        assert any(entry["location"].endswith("cause.tail") for entry in result.summary["related"])
    note["root_causes"][1]["cause"] = cause
    assert holmes_io._same_json(note, cart_claim._report(pending))
    old = pending["content"].encode()
    new = result.content.encode()
    span = result.summary["span"]
    i, a, b = span["start_byte"], span["removed_bytes"], span["inserted_bytes"]
    assert a > 0 and b > 0 and old[:i] == new[:i] and old[i + a :] == new[i + b :]
    assert new[:i] + old[i : i + a] + new[i + b :] == old
    assert saved == (history, pending)


@pytest.mark.parametrize(
    "other", ["加购", "AddItemAsync", "post /cart HTTP", "POST /cart?x=1", "ＡｄｄＩｔｅｍ", "加 购"]
)
@pytest.mark.parametrize("field", ["pre", "evidence", "alternatives", "other"])
def test_recheck_other_mentions_in_qualifiers_and_alternatives(other, field):
    kwargs = {"pre": other} if field == "pre" else {"other": {field: [other]}}
    history, pending = scenario(**kwargs)
    assert not qualification.preview(history, pending)


@pytest.mark.parametrize(
    "cause",
    [
        "加购慢了 300ms",
        "可能" + _GROUP,
        _GROUP + "，仅供参考",
        _GROUP + "；加购已测量",
        _GROUP.replace("gRPC", "支付服务"),
        _GROUP.replace("EmptyCart", "GetCart"),
        _GROUP.replace("GetCart/", ""),
        _GROUP.replace("280–340", "340–280"),
        _GROUP.replace("280–340", "0–320"),
        _GROUP.replace("280–340", "300–99999"),
        _GROUP.replace("280–340", "300"),
        _GROUP.replace("多出", "耗时"),
        _GROUP.replace("多出", "减少"),
        _GROUP.replace("280–340", "280.00–310.23"),
        _GROUP + "；" + _GROUP,
    ],
)
def test_not_every_manual_timing_question_has_a_safe_text_edit(cause):
    assert not qualification.preview(*scenario(cause=cause))


@pytest.mark.parametrize(
    "fault", ["extra", "fence", "duplicate", "signature", "status", "pending", "completion", "mismatch"]
)
def test_incomplete_or_conflicting_message_or_evidence_vetoes(fault):
    h, d = scenario()
    if fault == "extra":
        d["content"] += "suffix"
    if fault == "fence":
        d["content"] += _TICKS + "json\n{}\n" + _TICKS
    if fault == "duplicate":
        d["content"] = d["content"].replace('"root_causes":', '"root_causes":[], "root_causes":', 1)
    if fault == "signature":
        d["provider_specific_fields"] = {"signature": "private"}
    if fault == "status":
        h[-1]["status"] = "error"
    if fault == "pending":
        h[-1]["pending_approval"] = True
    if fault == "completion":
        h += front(_POST, cid="late")
    if fault == "mismatch":
        h[1]["tool_call_id"] = "other"
    assert not qualification.preview(h, d)


def test_no_unknown_key_or_private_strings_leave_the_draft():
    h, d = scenario(other={"private_unique_label": "每次调用仍然需要时间"})
    result = qualification.preview(h, d)
    assert result and "private_unique_label" not in repr(result)
    assert "root_causes.1.other" in {entry["location"] for entry in result.summary["related"]}


def _run(args, data):
    import subprocess
    import sys

    return subprocess.run(
        [sys.executable, "-I", "-B", "-S", "scripts/cart_write_preview.py", *args],
        input=data,
        capture_output=True,
        timeout=20,
        check=False,
    )


@pytest.mark.parametrize("pre", [None, "这次核对仅供内部参考"])
def test_cli_returns_only_the_summary_until_requested(pre):
    history, pending = scenario(pre=pre)
    before = json.dumps([*history, pending]).encode()
    note = qualification.preview(history, pending)
    public = _run(["--stdin"], before)
    private = _run(["--stdin", "--include-text"], before)
    assert public.returncode == private.returncode == 0 and not public.stderr + private.stderr
    assert json.loads(public.stdout) == {"version": 1, "sent": 0, "preview": note.summary}
    assert json.loads(private.stdout) == {**json.loads(public.stdout), "private_text": note.content}
    assert b"secret-reasoning" not in private.stdout and b"cartservice" not in public.stdout
    second = json.dumps([*history, {"role": "assistant", "content": note.content}]).encode()
    result = _run(["--stdin", "--include-text"], second)
    assert result.returncode == 0 and json.loads(result.stdout) == {"version": 1, "sent": 0, "preview": None}


@pytest.mark.parametrize(
    "args,data",
    [
        (["--learn", "--include-text"], b""),
        (["--stdin", "--learn"], b""),
        (["--stdin"], b'{"private":"value"}'),
        (["--stdin"], b'[{"role":"user","content":"private"}]'),
        (["--stdin"], b'[{"role":"assistant","role":"tool","content":"private"}]'),
        (["--stdin", "--include-text"], b'["private"]'),
        (["--stdin"], b"\xfcprivate"),
    ],
)
def test_cli_does_not_print_private_data_on_bad_input(args, data):
    result = _run(args, data)
    assert result.returncode == 2 and not result.stdout
    assert b"private" not in result.stderr and b"Traceback" not in result.stderr
