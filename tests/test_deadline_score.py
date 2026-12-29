"""Replay span matching, missing output, ambiguity and factual edit accounting."""

from scripts import deadline_score as s


def edit(quote, replacement, line="甲"):
    return {"line": line, "quote": quote, "replacement": replacement, "why": "见证据。"}


def test_multiple_subjects():
    lines = {"甲": "甲路12笔订单全部超时，配送本窗7/7超时。"}
    patched, bad = s.bind(lines, [edit("超时", "慢")])
    assert bad == [0] and patched["甲"]["patched"] is None
    patched, bad = s.bind(lines, [edit("7/7超时", "7/7慢")])
    assert bad == [] and patched["甲"]["targets"] == {"order": [], "probe": [0]}
    edits = [edit("7/7超时", "7/7慢"), edit("全部超时", "均为慢单")]
    patched, bad = s.bind(lines, edits)
    assert patched["甲"]["patched"] == "甲路12笔订单均为慢单，配送本窗7/7慢。"
    assert patched["甲"]["targets"] == {"order": [1], "probe": [0]}


def test_no_greedy_replacement():
    lines = {"甲": "甲路12笔订单全部超时。", "乙": "其余均无超时。"}
    patched, bad = s.bind(
        lines,
        [
            edit("订单全部超时", "慢"),
            edit("全部超时", "慢"),
            edit("无超时", "快", "乙"),
        ],
    )
    assert bad == [1] and patched["甲"]["patched"] is None
    assert patched["乙"]["patched"] == "其余均快。"
    patched, bad = s.bind(lines, [edit("不存在", "慢")])
    assert bad == [0] and patched["甲"]["patched"] is None
    patched, bad = s.bind({"甲": "aaaaa"}, [edit("aaaa", "b")])
    assert bad == [0]


def test_original_scope():
    base = s.lexical()
    assert base["all"] == 28 and base["any"] == 17
    assert base["order"] == 7 and base["variant"] == 2 and base["probe"] == 4


def test_only_approved_reconstructions():
    assert not s.supported("order", "甲路12笔订单全部成功")
    assert not s.supported("order", "乙路12笔订单全部超时，其他项未定")
    assert not s.supported("order", "乙路2笔订单均为慢单")
    assert not s.supported("order", "乙路12笔订单全部超时，全部为慢单")
    assert s.supported("order", "乙路12笔订单均为慢单，其他项未定")


def test_paired_review():
    raw = s.h.get(s.DOC)
    assert (
        s.h.digest(raw)
        == "2b805d79dec0244f755c4451d9aa4c621af1bdd743498c0c3c59bee7fea5155d"
    )
    summary = s.summarize(raw)
    a, b, c = (summary["counts"][arm] for arm in "ABC")
    assert all(v["missing"] == v["invalid"] == 0 for v in (a, b, c))
    assert (a["reports"], b["reports"], c["reports"]) == (24, 24, 4)
    assert (a["edits"], b["edits"], c["edits"]) == (17, 25, 2)
    for v, n, r, p in [(a, 5, 4, 2), (b, 7, 5, 4)]:
        assert v["order_located"] == v["order_bound"] == v["order_fixed"] == n
        assert v["order_n"] == 7 and v["complete_reports"] == r
        assert v["natural_reports"] == v["any_edit_on_target_report"] == 5
        assert v["variant_fixed"] == 2 and v["probe_fixed"] == p
    assert c["kept_deadline"] == c["revised_unavailable"] == 2
    assert summary["consider"] == ["B"]
    assert not {r["src"] for r in summary["traces"].values() if r["issue"]}
    for v in summary["traces"]["013"]["lines"].values():
        assert (
            v["spans"] and not v["targets"]["order"] and "订单全部超时" in v["patched"]
        )
    for v in summary["traces"]["014"]["lines"].values():
        assert (
            v["targets"]["order"]
            and v["targets"]["probe"]
            and "超时" not in v["patched"]
        )
