"""Check all combinations of correct, same and different service hypotheses."""

from itertools import product

from scripts import ticket_audit_result as r


def choices():
    before, after, labels, audits = {}, {}, {}, {}
    expected = {}
    for i, (a, b, x, y, j, p, d) in enumerate(
        product(
            "abc",
            "abc",
            range(2),
            range(2),
            "abc",
            "abc",
            ["neither", "first", "second", "both"],
        )
    ):
        k = str(i)
        labels[k] = {"service": "a", "fault": "toy"}
        before[k] = {"service": a, "dispatch": "send" if x else "hold"}
        after[k] = {"service": b, "dispatch": "send" if y else "hold"}
        audits[k] = {"J": {"service": j, "wrong": d}, "P": {"service": p}}

        def misses(target, left=a, right=b):
            return [i for i, name in enumerate([left, right]) if name != target]

        expected[k] = (
            misses("a"),
            [i for i, v in enumerate([x, y]) if v],
            {
                "direct": {"neither": [], "first": [0], "second": [1], "both": [0, 1]}[
                    d
                ],
                "J_service": misses(j),
                "P_service": misses(p),
            },
        )
    return (before, after, audits, labels), expected


def test_exhaustive():
    args, examples = choices()
    d = r.compare(*args)
    group = d["by_send_count"]
    score = d["score"]
    assert len(examples) == score["common"]["n"] == 1296
    for method, marks in score["metrics"].items():
        for k, (actual, released, candidates) in examples.items():
            pred = candidates[method]
            risk = [i for i in actual if i in released]
            flags = [i for i in pred if i in released]
            row = group[str(len(released))]
            subset = row["methods"][method]
            assert (k in row["wrong"]) == bool(risk)
            assert (k in row["without_wrong"]) == (not risk)
            assert (k in marks["first"]) == (bool(actual) and actual[:1] == pred[:1])
            assert (k in marks["exact"]) == (actual == pred)
            assert (k in marks["false_error"]) == (not actual and bool(pred))
            assert (k in subset["first_send"]) == (bool(risk) and risk[:1] == flags[:1])
            assert (k in subset["false_send"]) == (not risk and bool(flags))


def test_pair_sets_exclude_missing():
    (a, b, answers, labels), _ = choices()
    answers["20"]["J"] = None
    answers["666"]["P"] = None
    d = r.compare(a, b, answers, labels)
    assert d["score"]["common"]["n"] == 1294
    for method, pairs in d["pairs"].items():
        for mark, row in pairs.items():
            assert not {"20", "666"}.intersection(
                row["direct_only"] + row["inferred_only"]
            )
            groups = (
                d["score"]["groups"]["neither"]
                if mark == "false_error"
                else d["score"]["errors"]
            )
            assert row["n"] == groups["n"]
            assert groups["direct"][mark] - groups[method][mark] == len(
                row["direct_only"]
            ) - len(row["inferred_only"])
