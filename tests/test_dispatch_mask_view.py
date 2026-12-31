import json

from scripts import dispatch_mask_view as view


def test_validate_archived_page():
    result = view.score.verified()
    assert view.page(result) == view.DOC.read_text(encoding="utf8")
    stats = result["passes"][0]
    assert len(stats["unpaired"]) + stats["complete_pairs"]["A"]["n"] == len(
        result["rows"]
    )


def test_offline_observations_and_answer_labels(monkeypatch):
    obs = {"metrics": [{"name": "foo", "score": 3}], "samples": [100, 100]}
    row = {
        "series": "Q",
        "service": "assigned",
        "observed": obs,
        "step": 1,
        "prior": None,
        "case": "sample",
    }
    monkeypatch.setattr(view.score.study, "packets", lambda: ([], {"sample": row}))
    result = {
        "rows": {"sample": {"target": "actual", "observed": view.score.h.digest(obs)}},
        "answers": [{"sample": {"A": "other", "B": "actual"}}],
    }
    page = view.page(result)
    encoded = page.split('id="data">')[1].split("</script>")[0]
    item = json.loads(encoded)["sample"]
    assert item["answers"] == [
        {"A": ["other", "changed_wrong"], "B": ["actual", "fix"]}
    ]
    assert item["observed"] == obs and "<script src" not in page
