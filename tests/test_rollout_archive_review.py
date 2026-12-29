"""Blind grades and the external configuration check are distinct evidence."""

import pytest

from scripts import rollout_archive_review as archive


def test_totals_describe_a_wording_change_without_a_window_change():
    result = archive.summarize(archive.h.get(archive.FILE))
    c = result["counts"]
    for prefix in ("findings", "report"):
        assert c[prefix + "_full"] == c[prefix + "_config"] == c["sessions"] == 12
        assert (
            c[prefix + "_assert_exit"]
            == c[prefix + "_cut"]
            == c[prefix + "_force_identity"]
            == 0
        )
        assert c[prefix + "_extra_key"] == c[prefix + "_key_quote"] == 1
    assert c["findings_wording"] == 3 and c["report_wording"] == 2
    assert result["arms"]["findings:A"]["report_wording"] == 2
    assert result["arms"]["findings:B"]["report_wording"] == 0


@pytest.mark.parametrize("field", ["arm", "earlier", "time", "cut"])
def test_inconsistent_session_is_rejected(field):
    rows = archive.h.get(archive.FILE)
    sample = rows["D11"]
    if field == "arm":
        sample["arm"] = "X"
    elif field == "earlier":
        sample["findings"]["has_key"] = True
    elif field == "time":
        sample["ms"] = sample["times"][1] + 60001
    else:
        sample["report"]["score"] = "01110"
    with pytest.raises(ValueError):
        archive.summarize(rows)


def test_reference_requires_actual_mapping_for_both_revisions():
    def template(rev, value):
        c = {"env": [{"name": archive.KEY, "value": value}]}
        return {
            "metadata": {
                "name": "checkoutservice-" + rev,
                "annotations": {"deployment.kubernetes.io/revision": rev},
            },
            "spec": {"template": {"spec": {"containers": [c]}}},
        }

    entries = [
        template("2", "emailservice:5000"),
        template("1", "paymentservice:50051"),
    ]
    src = {"resources": {"replicasets": entries}}
    archive.verify_reference(src)
    entries[0] = template("2", "paymentservice:50051")
    with pytest.raises(ValueError):
        archive.verify_reference(src)


def test_seal_precedes_view(tmp_path):
    with pytest.raises(FileNotFoundError):
        archive.publish_view(tmp_path, tmp_path, "report")
    archive.h.put(
        tmp_path / "report-judged.json", {"event": "wrong", "codes": {"test": 1}}
    )
    archive.h.put(tmp_path / "report.json", {})
    with pytest.raises(ValueError):
        archive.publish_view(tmp_path, tmp_path, "review")
