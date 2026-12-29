"""A retained choice, an unsupported statement and a missing return are separate events."""

from scripts import probe_draft_score as s


def test_occurrences_in_original_order():
    value = {
        "alpha": {"why": s.LITERAL + "。" + s.LITERAL},
        "beta": {"why": "本次探针全部超时100毫秒"},
    }
    assert s.occurrences(2, value) == {"B": 2}
    assert s.occurrences(3, value) == {"A": 2}
    assert s.occurrences(2, None) == {}


def test_delta():
    full = {"issue": "", "choices": {"A": "P", "B": None}, "trace": {"first": "P"}}
    diff = {"issue": "", "choices": {"A": "P", "B": "B"}, "trace": {"first": "joint"}}
    err = {"issue": "answer", "trace": {"first": "none"}}
    cells = {
        (2, "G", "PO"): full,
        (2, "M", "PO"): diff,
        (3, "G", "OP"): err,
        (3, "M", "OP"): full,
    }
    assert s.delta(cells) == {
        "gain": [3],
        "loss": [2],
        "different": [[2, "B", None, "B"]],
        "unpaired": [3],
    }


def test_published():
    rows = s.h.get(s.DOC)
    assert (
        s.h.digest(rows)
        == "eb79fcb3ec599b550b257ff806bc6c86dce3d76ba9e199fcd28e43fb97eb95af"
    )
    result = s.summary(rows)
    g, m = (result["counts"][k] for k in ("G", "M"))
    assert not any(result["changes"].values()) and result["end_split"]
    for v in (g, m):
        assert v["n"] == v["first_P"] == v["issued_P"] == v["received_P"] == 12
        assert v["hit"] == 18 and v["switch_first"] == 2
        assert v["corrected_A"] == v["control_lead"] == 1
        assert not v["network"] and v["second_P"] == 0
    assert (g["both"], m["both"]) == (3, 2)
    assert (g["literal_reports"], m["literal_reports"], m["literal_lanes"]) == (0, 5, 7)
    src = s.trial.base.t.snap.source
    windows = src.read(src.SOURCE)["windows"]
    verified = set()
    extra = set()
    for view in result["windows"]:
        i = view["window"]
        for f, lane in zip(
            s.pages.old.LANES, s.trial.base.t.aliases(i)[0], strict=True
        ):
            reason = rows[view["slot"]]["answer"][f]["why"]
            if lane in view["literal"]:
                verified.add((i, lane))
            elif "下单全部超时" in reason:
                extra.add((i, lane))
            else:
                continue
            assert view["arm"] == "M" and view["trace"]["pages"] == 1
            orders = s.trial.base.orders.order_table(windows[i - 1], lane)
            assert len(orders) == 12 and all(o[-1] == "slow" for o in orders)
    assert verified == {
        (7, "B"),
        (8, "A"),
        (8, "B"),
        (9, "A"),
        (9, "B"),
        (10, "A"),
        (11, "B"),
    }
    assert extra == {(5, "A"), (5, "B")}
