"""The offline report must mirror 18 named diagnoses, including the extra log read."""

import subprocess
import sys
from html.parser import HTMLParser

import pytest

from scripts import sop_review_demo as demo


class Outline(HTMLParser):
    def __init__(self):
        super().__init__()
        self.targets = []
        self.cards = {}
        self.proof = {}
        self.summary = 0
        self.case = None
        self.card = False

    def handle_starttag(self, tag, attrs):
        attrs = dict(attrs)
        assert tag not in {"script", "img", "form", "iframe", "object", "link", "embed"}
        assert "src" not in attrs and not any(a.startswith("on") for a in attrs)
        if tag == "a":
            assert attrs["href"].startswith("#")
            self.targets.append(attrs["href"][1:])
        if tag == "section":
            self.case = attrs["id"]
            assert self.case not in self.cards
            self.cards[self.case] = []
            self.proof[self.case] = ""
        if tag == "article":
            self.cards[self.case].append("")
            self.card = True
        if tag == "summary":
            self.summary += 1

    def handle_endtag(self, tag):
        if tag == "section":
            self.case = None
        if tag == "article":
            self.card = False

    def handle_data(self, data):
        if self.case is None:
            return
        if self.card:
            self.cards[self.case][-1] += data
        else:
            self.proof[self.case] += data


@pytest.fixture(scope="module")
def document():
    return demo.render()


def test_links_and_controls_align_with_the_replay(document):
    outline = Outline()
    outline.feed(document)
    outline.close()
    assert outline.targets == list(outline.cards) == list(demo.CASES) == list(demo.ARMS_FOR)
    assert len(outline.targets) == outline.summary == 8
    assert sum(map(len, outline.cards.values())) == 18
    assert "default-src 'none'" in document and "http://" not in document and "https://" not in document
    for case, arms in demo.ARMS_FOR.items():
        assert len(arms) == len(outline.cards[case])
        assert demo.example(case)[1] in outline.proof[case]
        for arm, body in zip(arms, outline.cards[case], strict=True):
            row, _, reads = demo.run(case, arm)
            diagnosis = row["diagnosis"]
            budget = row["budget"]
            assert arm in body and demo.STATUS[diagnosis["status"]] in body
            assert (
                f"模型 {budget['model_calls']} 次 · 工具 {budget['tool_calls']} 次 · 读取 {len(reads)} 次"
                in body
            )
            target = diagnosis.get("object")
            if target:
                assert f"{target['kind']}/{target['name']}" in body
            assert all(s in outline.proof[case] for s in diagnosis["evidence"])
        assert all(u in outline.proof[case] for u in diagnosis["unknowns"])
        assert ("额外读取了" in outline.proof[case]) == (case == "one_hidden")
    assert "api-6c9f-a" in outline.proof["one_hidden"]


def test_replay_does_not_access_model_or_cluster(monkeypatch, document):
    def fail(*args, **kwargs):
        pytest.fail("unexpected application or network access")

    for name in (
        "triage.runner.load_dotenv",
        "triage.runner.load_scenarios",
        "triage.runner.lifecycle",
        "triage.runner.LLMClient",
        "triage.kube.KubectlRunner.run",
        "urllib.request.urlopen",
        "socket.create_connection",
    ):
        monkeypatch.setattr(name, fail)
    monkeypatch.setenv("LLM_API_KEY", "MUST_NOT_APPEAR")
    assert demo.render() == document and "MUST_NOT_APPEAR" not in document


def test_generated_page_is_reproducible_outside_repository(tmp_path, document):
    target = tmp_path / "review.html"
    args = [sys.executable, "-I", "-B", str(demo.ROOT / "scripts" / "sop_review_demo.py"), "--out", str(target)]
    subprocess.run(args, cwd=tmp_path, check=True, capture_output=True, timeout=45)
    assert target.read_bytes() == document.encode("utf8")
    target.write_bytes(b"prior")
    with pytest.raises(SystemExit):
        demo.main(["--out", str(target)])
    assert target.read_bytes() == b"prior"


def test_unmatched_replay_does_not_create_a_report(tmp_path, monkeypatch):
    original = demo.run

    def altered(case, arm):
        row, messages, reads = original(case, arm)
        if arm != "code":
            messages.append([{"role": "user", "content": "different reply"}])
        return row, messages, reads

    monkeypatch.setattr(demo, "run", altered)
    target = tmp_path / "drift.html"
    with pytest.raises(ValueError, match="unmatched replay"):
        demo.main(["--out", str(target)])
    assert not target.exists()


def test_observation_and_model_text_cannot_become_html(monkeypatch):
    original = demo.run

    def altered(case, arm):
        row, seen, reads = original(case, arm)
        row["diagnosis"]["evidence"] = ["<script>claim</script>"]
        row["diagnosis"]["cause"] = "</article><img src=x>"
        return row, seen, reads

    monkeypatch.setattr(demo, "run", altered)
    text = demo.render()
    assert "<script>" not in text and "<img" not in text
    assert "&lt;script&gt;claim" in text and "&lt;img src=x&gt;" in text
