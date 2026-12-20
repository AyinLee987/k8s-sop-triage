"""Two checks must locate the same submitted statement, visible reply and archived call."""

import json
from copy import deepcopy

import pytest
from test_cart_exclusion_retry import sample as filtered
from test_cart_reply_guards import _page, _raw
from test_claim_focus_guards import base
from test_decision_scope import _CARD
from test_failure_timing import card, cart, ok
from test_frontend_failures import SECRET

from scripts import trajectory_review
from triage import incident_latency as loc
from triage import review_notes, trajectory, wording


def sample(is_card, *, first=None, other=()):
    seed = base(is_card)
    rows = card() if is_card else cart()
    if is_card:
        rows[0].update(error=_CARD, severity="error")
    raw = _raw(first or _page(*rows), *other, _page(ok(11, ms=502)))
    for t in raw["tool_calls"]:
        t["result"]["data"] = "\n" + t["result"]["data"]
    raw["messages"] = [seed["messages"][0], *raw["messages"][:-1], seed["messages"][-1]]
    raw["result"] = seed["result"]
    return raw


def parts(raw):
    t = trajectory.review(raw)
    notes = review_notes.collect(raw, t)
    return t, wording.plan(raw, t, notes["series"], notes["coverage"], None)


def check(raw):
    before = deepcopy(raw)
    result = loc.inspect(raw, *parts(raw))
    assert raw == before
    text = loc.markdown(result)
    for secret in (
        "http.req.id",
        SECRET,
        "visa_electron",
        "GetQuote",
        "tool_call",
        "2026-",
        "frontend-test-private",
    ):
        assert secret not in text + json.dumps(result)
    return result, text


@pytest.mark.parametrize("is_card", [True, False])
@pytest.mark.parametrize("reverse_replies", [True, False])
@pytest.mark.parametrize("reverse_archive", [True, False])
def test_distinguish_issue_reply_archive_and_report_coordinates(is_card, reverse_replies, reverse_archive):
    raw = sample(is_card)
    user, first, a, second, b, draft = raw["messages"]
    first["tool_calls"].extend(second["tool_calls"])
    raw["messages"] = [user, first, *([b, a] if reverse_replies else [a, b]), draft]
    if reverse_archive:
        raw["tool_calls"].reverse()
    n, text = check(raw)
    assert n["turn"] == 2 and n["issued_turn"] == 1 and n["visible_from"] == 2
    assert n["issued"] == 1 and n["returned"] == 1 + reverse_replies and n["archive"] == 1 + reverse_archive
    assert n["completion_lines"] == ([2] if is_card else [1, 2, 3, 4])
    assert n["field"] == "root_causes.1.explains"
    assert ("拒卡错误" in text) == is_card
    if not is_card:
        assert n["unpaired"] == 4 and "第 1 至 4 行" in text


@pytest.mark.parametrize(
    "damage",
    [
        "wrong_field",
        "state",
        "replay",
        "compressed",
        "wrong_reply",
        "grade",
        "draft",
        "missing",
        "payload",
        "comparison",
    ],
)
def test_do_not_attach_to_damaged_or_different_material(damage):
    raw = sample(False)
    t, d = parts(raw)
    if damage == "wrong_field":
        d["edits"][0]["field"] = "root_causes.0.explains"
    elif damage == "state":
        t["state"] = "abstain"
    elif damage == "replay":
        t["events"][0]["visible_from"] += 1
    elif damage == "compressed":
        raw["num_compactions"] = 1
    elif damage == "wrong_reply":
        raw["messages"][2]["content"] += "x"
    elif damage == "grade":
        raw[next(iter(loc.grading_feedback.FIELDS))] = True
    elif damage == "draft":
        d["report_turn"] += 1
    elif damage == "missing":
        del raw["tool_calls"][0]["result"]["params"]
    elif damage == "payload":
        raw["tool_calls"][0]["result"]["data"] += " "
    elif damage == "comparison":
        raw["tool_calls"][1]["result"]["data"] += "malformed"
    assert loc.inspect(raw, t, d) is None


def test_equal_sized_other_burst_and_missing_source_are_not_substitutes():
    another = [{**row, "http.req.id": f"other-{i}"} for i, row in enumerate(cart())]
    raw = sample(False, other=[_page(*another)])
    assert not check(raw)[0]
    assert not check(base(False))[0]


def test_literal_witness_and_digit_class_are_not_interchangeable():
    def build(code):
        params, body = filtered(
            limit=8, available=4, removed=4, include='"http.resp.status": ' + code + "[0-9][0-9]|rpc error"
        )
        footer = body.split("\n", 4)[-1]
        lines = "\n".join(json.dumps(r) for r in cart()).replace("2026-01-01T00:00", "2026-01-02T14:01")
        return sample(False, first=(params, lines + "\n" + footer))

    n, text = check(build("5"))
    assert n["excluded"] == 4 and "无法从数量推断" in text and "ping" in text
    assert not check(build("4"))[0]


@pytest.mark.parametrize("is_card", [False, True])
def test_new_detail_only_on_private_overview(is_card, tmp_path):
    raw = sample(is_card)
    src = tmp_path / "incident.json"
    out = tmp_path / "result"
    src.write_text(json.dumps(raw), encoding="utf8")
    trajectory_review.prepare(src, out)
    page = (out / "local/overview.md").read_text(encoding="utf8")
    assert check(raw)[1] in page and "复核次因" in page
    (packet,) = (out / "packets").glob("*.json")
    assert "复核次因" not in packet.read_text(encoding="utf8")
    assert raw == json.loads(src.read_bytes())


@pytest.mark.parametrize("clock", ["00:00:00", "15:32:00", "00:00:01"])
def test_do_not_pin_a_different_named_second_to_the_only_burst(clock):
    raw = sample(False)
    report = json.loads(raw["result"])
    report["root_causes"][1]["explains"] = f"解释 {clock} 那 4 个 /cart 500（监控窗口之外）；对下单延迟贡献 0"
    raw["result"] = raw["messages"][-1]["content"] = json.dumps(report, ensure_ascii=False)
    assert bool(check(raw)[0]) == (clock == "00:00:00")
