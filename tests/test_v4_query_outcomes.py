"""Audit the time and object boundaries independently of worker success."""

import pytest

from scripts import v4_query_outcomes as study


def row(n, op, at, lines, duration=0.05):
    r = {"n": n, "at": at, "op": op, "duration": duration}
    if lines >= 0:
        r["lines"] = lines
    return r


def project(seq):
    return study.anonymize({"store-123456789-aaaaa"}, {"sol": seq, "astra": []})["sol"]


def test_later_exact_empty_is_not_recovery_and_only_one_episode():
    seq = project(
        [
            row(1, "logs store", 1, -1),
            row(2, "logs store", 2, 0),
            row(3, "logs store", 3, -1),
            row(4, "logs store", 4, 1),
        ]
    )
    (i, left), (j, right) = study.outcomes(seq, [])
    assert (i, j) == (1, 3)
    assert "later_exact_empty" in left and "prior_exact_empty" in right
    assert "later_exact" in left & right
    assert "episode" in left and "episode" not in right


def test_log_scope_and_instance_are_different_axes():
    seq = project(
        [
            row(1, "logs store-123456789-bbbbb sidecar", 1, -1),
            row(2, "logs store-123456789-bbbbb main", 2, 4),
            row(3, "logs store-123456789-bbbbb", 3, 5),
            row(4, "logs store-123456789-aaaaa", 4, 4),
        ]
    )
    ((_, flags),) = study.outcomes(seq, [])
    assert {
        "later_changed_container",
        "later_all_instead",
        "later_other_pod",
        "relation_outside",
    } <= flags
    assert "later_exact" not in flags
    assert study.compare(seq[2], seq[1]) == "one_instead"


def test_rounded_end_and_parallel_request_cannot_prove_a_retry():
    seq = project(
        [
            row(1, "logs store", 1, -1),
            row(2, "logs store", 1.061, 3),
            row(3, "logs store", 1.062, 3),
        ]
    )
    assert study.timing(seq[0], seq[1]) == "uncertain"
    assert study.timing(seq[0], seq[2]) == "later"
    assert study.timing(seq[2], seq[0]) == "prior"


def test_short_names_need_exact_workload_not_common_prefix():
    pods = {
        "store-123456789-aaaaa",
        "store-123456789-bbbbb",
        "store-api-123456789-aaaaa",
    }
    assert study.relation("store", pods) == "short_many"
    assert study.relation("store-api", pods) == "short_one"
    assert study.relation("stor", pods) == "outside"


def test_no_model_recovery_is_assumed_from_another_pods_success():
    data = study.h.get(study.FILE)
    summary = study.summarize(data)
    for m, failures, outside, success, prior in [
        ("sol", 122, 118, 578, 107),
        ("astra", 91, 91, 547, 90),
    ]:
        s = summary[m]
        assert s["failure"] == s["episode"] == failures
        assert s["relation_outside"] == outside and s["nonempty_listed"] == success
        assert s["alternative_prior"] == prior
        assert s["later_exact"] == s["peer_exact"] == 0
    data["FL01"]["sol"].pop()
    with pytest.raises(ValueError):
        study.summarize(data)
