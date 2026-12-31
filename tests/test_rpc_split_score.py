from copy import deepcopy

import pytest

from scripts import rpc_split_score as scoring

s = scoring.s


def fake_stage(stage, values):
    records = {}
    for j, v in stage.jobs.items():
        x = values.get(tuple(v))
        records[j] = {
            "marks": stage.decode(j, x) if x else None,
            "issue": "" if x else "exit",
            "usage": [111, 25, 20] if x else None,
        }
    return {"seal": stage.seal(), "jobs": stage.jobs, "records": records}


def sample(skip=False):
    pages = {}
    for case in s.audit.CASES:
        pages[case] = {
            "initial": {"工单": "慢"},
            "route": None,
            "tcp": {
                k: {s.TARGET: {"fast": 12, "slow": 0}} for k in ("healthy", "incident")
            },
            "timing": {
                k: {
                    "median_ms": 500 if k in ("before", "total") else 1,
                    "slow": 30 if k in ("before", "total") else 0,
                    "n": 30,
                }
                for k in s.audit.fixture.PARTS
            },
        }
    job = s.register(pages)
    item = {
        "side": "service",
        "part": "undecided",
        "parallel": "cartservice",
        "evidence": "观察",
    }
    original = {tuple(v): {**item, "tool": "tcp"} for v in job.jobs.values()}
    if skip:
        original.pop(("H01", "1"))
        pages["H03"]["timing"] = None
    first = fake_stage(job, original)
    after, reads = s.branches(pages, original)
    answers = {
        tuple(v): {**item, "part": "before" if v[-1] == "split" else "undecided"}
        for v in after.jobs.values()
    }
    if skip:
        answers.pop(("H01", "2", "tcp"))
    last = fake_stage(after, answers)
    check = s.judgments(pages, original, answers)
    support = fake_stage(
        check,
        {
            tuple(v): {"support": "supported", "conflict": "no", "note": "合理"}
            for v in check.jobs.values()
        },
    )
    return pages, {
        "reads": reads,
        "first": first,
        "last": last,
        "support": support,
        "source": s.DIGEST,
    }


def test_roster_real_choice_follows_request():
    pages, raw = sample()
    x = scoring.build(pages, raw)
    assert x["support"]["free"]["support"] == {"supported": 8}
    assert x["usage"]["support"]["calls"] == 40
    assert x["results"]["tools"]["tcp"] == 8
    assert x["results"]["arms"]["free"] == x["results"]["arms"]["tcp"]
    assert x["results"]["arms"]["free"]["joint"]["correct"] == 0
    assert x["results"]["arms"]["split"]["joint"]["correct"] == 4
    assert not x["results"]["decision"]["extra_value"]
    assert "观察" not in s.h.encode(raw)


def test_missing_responses_and_unavailable_sources():
    pages, raw = sample(True)
    x = scoring.build(pages, raw)
    assert x["usage"]["first"]["issues"] == {"exit": 1}
    assert x["usage"]["last"]["calls"] == 24
    assert x["usage"]["support"]["calls"] == 30
    assert x["support"]["free"]["support"]["missing"] == 2
    assert x["support"]["total"]["support"]["missing"] == 3
    assert x["reviews"]["H01"]["1"]["first"] is None
    assert x["reviews"]["H01"]["2"]["tcp"] is None
    assert x["reviews"]["H03"]["2"]["split"] is None
    assert x["results"]["arms"]["free"]["joint"]["missing"] == 2


def test_support_follows_exact_shuffled_pair_without_changing_score():
    pages, raw = sample()
    original = scoring.build(pages, raw)
    votes = raw["support"]
    (idx,) = [j for j, job in votes["jobs"].items() if job == ["H02", "2", "split"]]
    votes["records"][idx]["marks"] = s.inspect_review(
        {"support": "unsupported", "conflict": "yes", "note": "交接与判定冲突"}
    )
    result = scoring.build(pages, raw)
    assert result["results"] == original["results"]
    assert result["reviews"]["H02"]["2"]["split"] == {
        "support": "unsupported",
        "conflict": "yes",
    }
    assert result["reviews"]["H02"]["1"]["split"]["conflict"] == "no"
    assert result["reviews"]["H02"]["2"]["total"]["conflict"] == "no"
    assert "交接与判定冲突" not in s.h.encode(result)


@pytest.mark.parametrize("phase", ["first", "last", "support"])
@pytest.mark.parametrize("piece", ["jobs", "seal", "records"])
def test_crossed_seal(phase, piece):
    pages, raw = sample()
    ref = raw[phase][piece]
    if piece == "seal":
        ref["model"] = "changed"
    else:
        ref.pop("001")
    with pytest.raises(ValueError):
        scoring.build(pages, raw)


@pytest.mark.parametrize("f", ["prefix", "requested", "returned", "branches", "copy"])
def test_changed_receipt(f):
    pages, raw = sample()
    raw["reads"][0][f] = {} if f == "branches" else "test"
    with pytest.raises(ValueError):
        scoring.build(pages, raw)


def test_page_hash():
    pages, raw = sample()
    altered = deepcopy(pages)
    altered["H03"]["timing"]["before"]["median_ms"] = 42
    with pytest.raises(ValueError):
        scoring.build(altered, raw)


def test_published_pairs():
    score = scoring.verified()
    results = score["results"]
    decision = results["decision"]
    assert results["tools"] == {
        "none": 0,
        "total": 0,
        "split": 8,
        "tcp": 0,
        "missing": 0,
    }
    assert results["arms"]["free"] == results["arms"]["split"]
    assert decision["extra_value"] and decision["rule_covers_gains"]
    assert decision["gains"] == [["H02", "1"], ["H02", "2"], ["H03", "1"], ["H03", "2"]]
    assert not decision["replacement_gains"] and not decision["auto_adopt"]
    assert not decision["consider_validation"] and not decision["missing"]
    assert results["changes"]["free_to_tcp"]["rescued"] == [["H01", "1"], ["H01", "2"]]
    assert results["changes"]["free_to_tcp"]["joint"]["correct_to_undecided"] == 6
    assert results["changes"]["first_to_free"]["joint"]["undecided_to_correct"] == 6
    assert results["changes"]["first_to_free"]["joint"]["wrong_to_correct"] == 0
    assert all(d["cart"] == 0 for d in results["arms"].values())
    for case in results["cases"].values():
        assert all(
            row["split"]["joint"] == case["rules"]["split"]["joint"]
            for row in case["runs"].values()
        )
    assert "promo-feed-sync" in s.FINAL["properties"]["parallel"]["enum"]
    assert score["rows"]["H02"]["1"]["total"]["parallel"] == "none"
    assert score["reviews"]["H02"]["1"]["total"]["conflict"] == "yes"
    assert score["support"]["split"]["support"] == {"supported": 8}
