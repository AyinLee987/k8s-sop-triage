import shutil
from pathlib import Path

import pytest

from scripts import checkpoint_rpc as report
from scripts import harness_session as h

DOCS = Path(__file__).resolve().parents[1] / "docs"


def test_public_checkpoint_reproduces_four_paragraphs():
    text = report.render(DOCS)
    blocks = text.split("\n\n")
    assert len(blocks) == 4 and text == text.strip()
    archive, independent, handoff, cart = blocks
    assert "20 道网络题" in archive and "68 次诊断" in archive
    assert "7,680 笔调用" in independent and "**2/10、4/10、9/10**" in independent
    assert "给一条命中 3/4" in handoff and "90 份登记稿" in handoff
    assert "36–139 毫秒" in cart and "2/4 对" in cart and "复核 16 次" in cart


@pytest.mark.parametrize("fault", ["target", "receipt", "logs"])
def test_absence_of_replica_controls_needs_tickets_and_receipts(tmp_path, fault):
    coverage = h.get(DOCS / "RPC_ARCHIVE_COVERAGE.json")
    queries = h.get(DOCS / "V4_QUERY_OUTCOMES.json")
    session = queries["FL04"]["sol"]
    if fault == "target":
        revisions = next(r for table in coverage["tables"] for r, tags in table if tags)
        revisions.append(1)
    elif fault == "receipt":
        for row in session:
            if row[1] == "endpointslices":
                row[8] = 0
    else:
        next(r for r in session if r[1] == "logs" and r[8] > 0)[10] = 2
    h.put(tmp_path / "RPC_ARCHIVE_COVERAGE.json", coverage)
    h.put(tmp_path / "V4_QUERY_OUTCOMES.json", queries)
    with pytest.raises(ValueError, match="V4"):
        report._archive(tmp_path)


@pytest.mark.parametrize("fault", ["concrete_error", "dropped_wait", "certainty"])
def test_same_hit_count_cannot_hide_different_diagnoses(tmp_path, fault):
    shutil.copyfile(DOCS / "CROSSED_RPC.json", tmp_path / "CROSSED_RPC.json")
    decisions = h.get(DOCS / "CROSSED_RPC_DECISIONS.json")
    rows = {(x["index"], x["view"]): x for x in decisions["results"]}
    if fault == "concrete_error":
        rows[3, "B"]["act"]["首查"] = report.rpc.v.RECEIVER
    elif fault == "dropped_wait":
        rows[9, "C"]["act"]["次因位置"] = "无"
    else:
        rows[4, "C"]["read1"]["能确认具体网络故障端"] = True
    h.put(tmp_path / "CROSSED_RPC_DECISIONS.json", decisions)
    with pytest.raises(ValueError, match="crossed RPC decisions"):
        report._independent(tmp_path)


@pytest.mark.parametrize("fault", ["missing", "citation", "unsupported", "changed"])
def test_unchanged_third_draft_score_does_not_prove_self_review(tmp_path, fault):
    rows = h.get(DOCS / "RPC_HANDOFFS.json")
    stages = rows[0]["stages"]
    if fault == "missing":
        stages[0] = None
    elif fault == "citation":
        rows[0]["citations"] = [[2, 1, True]]
    elif fault == "unsupported":
        stages[1][2] = "是"
    else:
        stages[3][0] = report.rpc.v.CALLER
    h.put(tmp_path / "RPC_HANDOFFS.json", rows)
    with pytest.raises(ValueError, match="staged RPC"):
        report._staged(tmp_path)


@pytest.mark.parametrize("fault", ["cart", "scope", "missing"])
def test_paired_cart_claim_requires_sufficient_runs_and_stable_judgments(
    tmp_path, fault
):
    cart = h.get(DOCS / "CART_LIMIT.json")
    reviews = h.get(DOCS / "REFERENCE_SCOPE.json")
    if fault == "cart":
        cart[0]["rows"][0]["recommendations"] = False
    elif fault == "scope":
        reviews[0]["answers"]["A"]["extras"] += 1
    else:
        reviews[0]["answers"] = None
    h.put(tmp_path / "CART_LIMIT.json", cart)
    h.put(tmp_path / "REFERENCE_SCOPE.json", reviews)
    with pytest.raises(ValueError, match="paired"):
        report._cart(tmp_path)
