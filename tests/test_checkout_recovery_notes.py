"""Offline checks for the staged, no-future-evidence handoff."""

from copy import deepcopy

import pytest

from scripts import checkout_recovery_notes as r


@pytest.fixture(scope="module")
def rows():
    return r.source()


def test_reveal_adjusted_business_only_in_last_data_page(rows):
    assert set(r.design().values()) == {(i, k) for i in (6, 12) for k in ("AB", "BA")}
    for cell in r.design().values():
        tickets = ["a" * 16, "b" * 16, "c" * 16]
        prompt, replies = r.task(rows, cell, tickets)
        assert "12/12" in prompt and tickets[1] not in prompt
        assert "0/12" not in prompt and "/12" not in replies[0]["text"]
        assert tickets[2] not in replies[0]["text"]
        assert "0/12" in replies[1]["text"] and "12/12" in replies[1]["text"]
        assert "复核" not in (
            prompt + replies[0]["text"] + replies[1]["text"] + r.h.encode(r.FORM)
        )
        assert "复核" in replies[2]["text"]
        assert r.shift_session._session.route_receipt.valid_replies(replies)
        assert "stage" not in prompt and "delay" not in prompt
        mutated = deepcopy(rows)
        mutated[cell[0]]["A"]["lower"] = 9
        after, other = r.task(mutated, cell, tickets)
        assert (prompt, replies[0]) == (after, other[0])
        assert replies[1] != other[1]


def test_timed_evidence_limits(rows):
    for cell in r.design().values():
        a, b, c = r.pages(rows, cell)
        assert ("配送 8/8" in a) == (cell[0] == 6)
        assert b.count("0/8" if cell[0] == 6 else "0/7") == 6
        assert ("甲 0/12" in c) == (cell[1] == "AB")
        assert ("乙 0/12" in c) == (cell[1] == "BA")


def test_prefix_excludes_all_future_text_and_response():
    fake = (
        {
            "notes": ["第一稿", "第二稿", "第三稿"],
            "checks": [{"x": "私有引用"}],
            "final": "终稿",
        },
        {"ticket": "私有票据"},
    )
    data = dict.fromkeys(r.design(), fake)
    for i in (1, 2, 3):
        view = r.prefix(data, i)
        encoded = r.h.encode(view)
        assert all(word not in encoded for word in ("私有", "终稿", "ticket"))
        assert ("第三稿" in encoded) == ("0/12" in encoded) == (i == 3)
        assert ("第二稿" in encoded) == (i >= 2)
        assert all(len(pages) == i for pages in view["records"].values())
    with pytest.raises(ValueError):
        r.prefix(data, 4)


def test_self_report_must_point_to_available_page_and_unique_verbatim_claim():
    raw = [{"note": n} for n in ("两路慢", "甲快，甲快", "甲路快，乙路慢")]
    reports = [
        {"i": i, "j": j, "x": text, "y": "理由"}
        for i, j, text in (
            (2, 3, "甲快，甲快"),
            (2, 2, "甲快"),
            (3, 3, "甲路快"),
            (1, 1, "没有说过"),
            (3, 1, "乙路慢"),
            (0, 0, "两路慢"),
        )
    ]
    out = r.unpack([*raw, {"rows": reports, "text": "交班"}])
    assert [v["anchored"] for v in out["checks"]] == [
        False,
        False,
        True,
        False,
        True,
        False,
    ]
    assert r.unpack(None) is None
    assert r.unpack([*raw, {"rows": [], "text": "交班"}])["checks"] == []


def test_published_prefixes_recompute_from_order_windows():
    data = r.h.get(r.trial.SOURCE.with_name("CHECKOUT_RECOVERY_NOTES.json"))
    stats = r.summarize(data)
    assert stats["sessions"] == stats["final_aligned"] == stats["probe_only_wrong"] == 4
    assert stats["disagreements"] == stats["reports"] == 0
    assert all(stats[f"page{i}_aligned"] == 8 for i in (1, 2, 3))
    data["reads"]["03"]["response"]["notes"][1] += "事后补入"
    with pytest.raises(ValueError):
        r.summarize(data)
