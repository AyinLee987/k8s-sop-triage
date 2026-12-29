import shutil
from pathlib import Path

import pytest

from scripts import checkpoint_review as report

DOCS = Path(__file__).resolve().parents[1] / "docs"


def test_verified_paragraphs_in_order():
    archive = (DOCS / "HARNESS_CHECKPOINT.md").read_text(encoding="utf8").split("\n\n")
    paragraphs = report.render(DOCS).split("\n\n")
    assert len(paragraphs) == 5 and all(p in archive for p in paragraphs)
    reviews, replay, cart, buckets, drafts = paragraphs
    assert "3/3" in reviews and "57 份对照分别另报 1、0 份" in reviews
    assert "5/8 窗" in replay and "2/8 窗" in replay
    assert "Sol 48 次" in cart and "8/8 窗" in cart and "4/8" in cart
    assert "0/10 到 7/10" in buckets and "2 场健康对照" in buckets
    assert "60 次选择" in drafts and "2 份终稿" in drafts


@pytest.mark.parametrize("fault", ["early", "change", "unverified"])
def test_a_correct_alert_alone_is_not_a_verified_first_error(tmp_path, fault):
    src = report.review.FILE
    votes = report.h.get(src)
    sequence = votes["bins"][5]
    if fault == "early":
        sequence[0][0] = True
    elif fault == "change":
        sequence[2][2] = True
    else:
        sequence[2][3] = False
    report.h.put(tmp_path / src.name, votes)
    with pytest.raises(ValueError, match="independent first-step"):
        report._reviews(tmp_path)


def test_rejects_a_correct_final_after_a_premature_cart_decision(tmp_path):
    operation = report.carts.t.sim.cart.FILE
    shutil.copyfile(operation, tmp_path / operation.name)
    votes = report.h.get(report.carts.FILE)
    votes[1]["choices"][1] = votes[1]["choices"][2]
    report.h.put(tmp_path / report.carts.FILE.name, votes)
    with pytest.raises(ValueError, match="cart handoff"):
        report._cart(
            tmp_path, (DOCS / "HARNESS_TRANSFER.md").read_text(encoding="utf8")
        )


def test_evidence_directory_and_reported_self_citations_are_checked(tmp_path):
    for src in (
        report.carts.t.sim.cart.FILE,
        report.carts.FILE,
        report.review.FILE,
        report.bounds.source.FILE,
        DOCS / "HARNESS_TRANSFER.md",
    ):
        shutil.copyfile(src, tmp_path / src.name)
    data = report.h.get(report.author.FILE)
    data[5]["citations"].append([3, 3, True, False])
    report.h.put(tmp_path / report.author.FILE.name, data)
    with pytest.raises(ValueError, match="self-references"):
        report.render(tmp_path)


def test_manual_annotations_cannot_be_inferred_from_header_grades():
    text = (DOCS / "HARNESS_TRANSFER.md").read_text(encoding="utf8")
    with pytest.raises(ValueError, match="final examples"):
        report._final_errors(text.replace("数字错误仍在", "待审"))
