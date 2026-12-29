import pytest

from scripts import rpc_archive_coverage as c


def test_controls_track_revision_and_secondary_targets():
    table = c.cohort(
        ["target-a", "b", "c", "d"],
        {
            "target-a-123456789-aaaaa",
            "target-a-123456789-bbbbb",
            "target-a-11111111-ddddd",
            "b-aaaaaaaaaa-55555",
            "b-333333333-bbbbb",
            "c-12345678-aaaaa",
        },
        {
            "mechanism": "cpu",
            "also": [
                {
                    "mechanism": "network",
                    "type": "net_delay",
                    "object": {"name": "target-a"},
                },
                {"mechanism": "network", "type": "net_loss", "object": {"name": "d"}},
            ],
        },
    )
    assert {c.category(revs): labels for revs, labels in table} == {
        "missing": [2],
        "same_revision": [1],
        "different_only": [],
        "single": [],
    }


def test_receipts_are_not_reply_text():
    receipt = {
        "at": 0,
        "duration": 0,
        "n": 1,
        "op": "logs first",
        "digest": "a" * 64,
        "lines": 2,
        "bytes": 16,
    }
    failed = {"at": 1, "duration": 0, "n": 2, "op": "logs second"}
    assert c.verify_job([receipt, failed], {"first"})
    assert not c.verify_job([receipt, failed], {"first", "second"})
    with pytest.raises(ValueError):
        c.verify_job([dict(receipt, text="reply")], {"first"})
    with pytest.raises(ValueError):
        c.verify_job([dict(receipt, lines=0)], {"first"})


@pytest.mark.parametrize(
    "bad", [[[True], []], [[0], []], [[], [0]], [[], [True]], [[], [3]]]
)
def test_reject_bad_counts(bad):
    data = c.h.get(c.FILE)
    data["tables"][0][0] = bad
    with pytest.raises(ValueError):
        c.summarize(data)


def test_audit():
    r = c.summarize(c.h.get(c.FILE))
    assert r["defaults"] == 11
    assert r["groups"] == {"pods": 509, "single": 509, "missing": 1}
    assert r["tables"] == {
        "all": 34,
        "all_same_revision": 0,
        "all_different_only": 0,
        "network": 20,
        "network_same_revision": 0,
        "network_different_only": 0,
    }
    assert r["kinds"] == {"net_delay": 16, "net_loss": 4}
    assert r["targets"] == {"single": 20}
    assert r["matching_log_sets"] == 68
    assert r["log_groups"] == {
        "sol": 509,
        "sol_multiple": 0,
        "astra": 509,
        "astra_multiple": 0,
    }
    assert r["pod_tables"] == {"15": 66, "14": 2}
    totals = r["calls_and_sessions"]
    assert totals["endpointslices"] == [71, 71, 68, 68]
    assert totals["endpoints"] == [71, 71, 67, 67]
    assert totals["logs"] == [1334, 1125, 68, 68]
    assert [sum(t[i] for t in totals.values()) for i in (0, 1)] == [1835, 1622]
