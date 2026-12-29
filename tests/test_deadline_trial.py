"""No previous reasons or missing order pages are supplied as facts to a reviewer."""

import pytest

from scripts import deadline_trial as t


def test_staged_inputs():
    stage = t.prepare()
    assert stage.seal() == {
        "sign": "a6e6c87ca94b91a238fda58c445afad35fffde2e7a62fd6dd2222e7b7d4f99ab",
        "shape": "409bbca5a6b5ddd32c6f63ae693b54e5a85e89c98dd2ae4910f2185ee0622556",
        "model": "gpt-6.3-astra",
        "effort": "high",
    }
    posts = t.papers()
    old = t.h.get(t.previous.DOC)
    by = {(p, a): stage.prompts[k] for k, (p, a, _) in stage.jobs.items()}
    assert len(by) == 52
    for k, v in posts.items():
        a, b = (by[k, arm] for arm in "AB")
        assert a == b.replace(v["extra"] + "\n", "")
        assert "截止" not in a and t.trial.MARK not in b
        assert "超时" not in b.split("待核稿\n")[0]
        assert ("到支付通过的日志差" in a) == (len(old[k]["calls"]) == 2)
        assert a.endswith(
            "\n".join(
                line + "｜" + old[k]["answer"][f]["why"]
                for line, f in zip("甲乙", t.base.old.LANES, strict=True)
            )
        )
    for k in ("D1", "D2", "U1", "U2"):
        assert by[k, "C"].endswith("甲｜" + t.AD)
        assert ("DeadlineExceeded" in by[k, "C"]) == k.startswith("D")


def test_open_response_allows_no_edits():
    assert t.validate({"edits": []}) == {"edits": []}
    for r in (
        {"edits": ["甲"]},
        {"edits": [{"line": "甲", "quote": "", "replacement": "", "why": "有疑问"}]},
        {"edits": [], "answer": "wrong"},
    ):
        with pytest.raises(ValueError):
            t.validate(r)
