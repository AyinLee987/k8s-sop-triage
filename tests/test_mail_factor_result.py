import json

import pytest

from scripts import mail_factor_result as r


def test_grade_packets_separate_rewrites_from_explanations(monkeypatch):
    panel = {
        "说明": "plain",
        "rows": {"E07": {"service": "emailservice", "mode": "grpc"}},
    }
    monkeypatch.setattr(
        r.study,
        "arguments",
        lambda _: {"T": r.q.REQUEST + "\n" + r.h.encode({"附表": panel})},
    )
    p = {"answer": "\n".join("entry" + str(i) for i in range(1, 151))}
    item = {
        "report": "private_new_draft_text",
        "quote": "reviewed_excerpt",
        "action": "保留",
        "basis": "private_explanation",
        "references": ["E07"],
    }
    g, e, answers = r.assessments(p, {("T", 1): item})
    assert len(g.jobs) == 4 and len(e.jobs) == 2 and len(answers) == 2
    for j, text in g.prompts.items():
        assert "private_explanation" not in text and "reviewed_excerpt" not in text
        assert ("private_new_draft_text" in text) == (g.jobs[j][0] == "T")
        assert "FV07" not in text
    for text in e.prompts.values():
        assert "private_new_draft_text" not in text and "private_explanation" in text
        packet = json.loads(text.removeprefix(r.reader.REQUEST))
        assert packet["附表"] == panel
        assert set(packet["复核"]) == {"quote", "action", "basis", "references"}
        assert set(packet["原稿节选"]) == {str(i) for i in r.study.EVIDENCE}
    no = {
        "boundary": False,
        "withdraw": False,
        "boundary_quote": "",
        "withdraw_quote": "",
        "supported": False,
        "invented": False,
    }
    assert e.decode("001", no)["boundary"] is False
    with pytest.raises(ValueError):
        e.decode("001", {**no, "boundary": True, "boundary_quote": "reviewed_excerpt"})


def test_no_unsealed_dispatch(tmp_path, monkeypatch):
    monkeypatch.setattr(r, "capture", lambda _: ({"unexpected": "input"}, None, None))
    monkeypatch.setattr(r, "SEALED", "bad")
    with pytest.raises(ValueError):
        r.execute(tmp_path, run=True)
    assert not (tmp_path / r.study.FOLDER).exists()


def test_published_votes_keep_endpoint_disagreements_visible():
    data = r.verified()
    assert data["cost"]["total"]["valid"] == 52
    assert not data["advance"] and not data["checks"]["G_corrected"]
    seen = data["groups"]
    assert [seen[k]["counts"]["strict"] for k in "ABPTG"] == [0, 0, 1, 1, 1]
    assert [seen[k]["counts"]["success"] for k in "ABPTG"] == [0, 0, 2, 1, 1]
    assert seen["G"]["copies"][1]["grade"]["mail"]["position"] == "split"
    assert seen["P"]["copies"][0]["grade"]["mail"]["undecided"] == "yes"
    assert seen["T"]["copies"][1]["grade"]["mail"]["position"] == "no"
    assert all(g["stable"]["cpu_credit"] for g in seen.values())
    assert [
        (a, v["copy"])
        for a, g in seen.items()
        for v in g["copies"]
        if v["review"]["exact"]
    ] == [("P", 1)]
    assert sum(g["counts"]["section"] for g in seen.values()) == 9
    assert not any(
        g["counts"]["boundary"] or g["counts"]["corrected"] for g in seen.values()
    )
