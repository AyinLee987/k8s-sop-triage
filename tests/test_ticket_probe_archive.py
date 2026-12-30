"""R287. Verify anonymous review references and votes without the private run log."""

import pytest

from scripts import ticket_probe_archive as a


def test_claim_projection():
    hidden = "private text"
    report = a.h.encode(
        {
            "root_causes": [
                {
                    "object": "shop/Deployment/cartservice",
                    "role": "secondary",
                    "mechanism": "cpu",
                    "cause": hidden,
                    "alternatives": [{"mechanism": "network"}],
                },
                {"object": "otherfrontend", "role": "primary", "mechanism": hidden},
                {
                    "object": "redis-cart or cartservice",
                    "role": hidden,
                    "mechanism": "network",
                },
            ]
        }
    )
    assert a.labels(report) == [
        [["cartservice"], "secondary", "cpu"],
        [[], "primary", None],
        [["cartservice", "redis-cart"], None, "network"],
    ]
    assert a.labels("no code") is None


def test_display_generated_pod_names_without_disclosing_the_suffix():
    def show(name):
        report = a.h.encode(
            {
                "root_causes": [
                    {
                        "object": "shop/Pod/" + name,
                        "role": "primary",
                        "mechanism": "network",
                    }
                ]
            }
        )
        return a.labels(report)

    for service in ("redis-cart", "cartservice"):
        value = show(service + "-68dc87ddd9-87zvt")
        assert value == [[[service], "primary", "network"]]
        assert "87zvt" not in a.h.encode(value)
        for invalid in (
            service + "-proxy",
            "not-" + service,
            service + "-68dc87ddd9-87zvt-extra",
        ):
            assert show(invalid) == [[[], "primary", "network"]]


def paper():
    return {
        "answer": "unpublished",
        "ticket": "confidential",
        "observed": {
            "queries": {
                "calls": 3,
                "complete": 1,
                "filtered": 1,
                "failed": 1,
                "repeat": 0,
                "logs": 1,
            },
            "elapsed": 22,
            "timeout": False,
            "passed_to_grader": True,
            "usage": [{"input_tokens": 1, "output_tokens": 2, "secret": 3}],
        },
        "probe": {
            "interval_s": 170.3,
            "offsets": [[1, 2], [1, 2]],
            "rows": [
                {
                    "service": k,
                    "container": "main",
                    "mode": "grpc",
                    "status": "ok",
                    "success": 17,
                    "slow": 5,
                    "failed": 0,
                    "unknown": 0,
                }
                for k in sorted(a.SERVICES)
            ],
        },
    }


def test_reject_excess_fields_and_bad_counters():
    x = paper()
    y = a.projection(x)
    assert y["observed"]["usage"] == [1, 2, 0]
    assert all(
        s not in a.h.encode(y) for s in ("unpublished", "confidential", "secret")
    )
    for key in ("uid", "slow", "failed", "success"):
        case = paper()
        case["probe"]["rows"][0][key] = 21 if key != "success" else 4
        with pytest.raises(ValueError):
            a.projection(case)
    x["observed"]["queries"]["calls"] = 2
    with pytest.raises(ValueError):
        a.projection(x)


def sample():
    cases = {k: a.projection(paper()) for k in a.q.CASES}
    for k in a.q.CASES[1:]:
        cases[k]["observed"]["passed_to_grader"] = False
    jobs = a.q.t.numbered([["FL04", k, i] for k in ("A", "B", "C") for i in (1, 2)])
    reviews = {j: {"issue": "exit", "marks": None} for j in jobs}
    reviews["006"] = {"issue": "", "marks": {"refs": ["E02"]}}
    delivered = [["FL04", "original", 1], ["FL04", "C", 2]]
    grades = a.q.t.numbered([[*key, i] for key in delivered for i in (1, 2)])
    return {
        "cases": cases,
        "review_jobs": jobs,
        "review": reviews,
        "claims": [{"task": v, "roots": None} for v in delivered],
        "grade_jobs": grades,
        "grade": {j: {"issue": "content", "marks": None} for j in grades},
    }


def test_author_timeout_and_review_errors_never_remove_an_incident():
    z = a.derive(sample())
    assert len(z["cases"]) == 5
    assert z["totals"]["A"]["missing"] == 20
    assert z["totals"]["original"]["missing"] == 10


def test_unknown_references_and_unmatched_or_duplicate_votes():
    x = sample()
    x["review"]["006"]["marks"]["refs"] = ["E18"]
    with pytest.raises(ValueError):
        a.derive(x)
    x = sample()
    x["grade_jobs"]["001"] = ["FL04", "B", 1, 1]
    with pytest.raises(ValueError):
        a.derive(x)
    x = sample()
    x["claims"].append(x["claims"][0])
    with pytest.raises(ValueError):
        a.derive(x)
