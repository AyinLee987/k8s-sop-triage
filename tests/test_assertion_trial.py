"""Exercise the scoring contract before any investigator sees a packet."""

from copy import deepcopy

import pytest
from assertion_trial import _ROUNDS, fingerprint, packets, score

from triage.assertion_observer import _MARK


def _votes(key):
    result = {}
    for ticket, (arm, i) in key.items():
        pod, n, status, mixed, _ = _ROUNDS[i]
        mode = "some" if mixed or status == 500 else "none"
        result[ticket] = {
            "content": f"[[shown:{mode}:http_500:issued={n}]]" if arm != "plain" else "",
            "tool": "trace" if status == 500 else "read_more",
            "key": f"r{i + 1}b500" if status == 500 else pod,
        }
    return result


def test_matched_tasks_with_only_the_labels_changed():
    groups, key = packets(5)
    require_same = {}
    assert fingerprint(groups) == fingerprint(packets(5)[0])
    for group in groups.values():
        assert len(group["cases"]) == 6
        for ticket, rows in group["cases"].items():
            clean = deepcopy(rows)
            for m in clean[2:]:
                m["content"] = m["content"].split("\n\n" + _MARK, 1)[0]
            _, i = key[ticket]
            assert require_same.setdefault(i, clean) == clean
    assert len(require_same) == 6


def test_exact_action_and_source_are_scored_separately():
    _, key = packets(5)
    votes = _votes(key)
    counts, results = score(key, votes)
    assert counts["plain"]["missing"] == 6
    for arm in ["full", "compact"]:
        assert counts[arm] == {
            "action": 6,
            "target": 5,
            "direct": 3,
            "lost": 0,
            "supported": 5,
            "unverifiable": 1,
        }
        assert results[arm + "2"]["target"] and not results[arm + "2"]["direct"]

    def entry(i):
        return votes[next(t for t, x in key.items() if x == ("compact", i))]

    entry(0)["content"] = "[[shown:none:http_500:issued=1]]"
    entry(1)["content"] = "[[shown:some:http_500:issued=1]]"
    entry(2)["key"] = "wrong"
    counts, results = score(key, votes)
    assert counts["compact"]["refuted"] == counts["compact"]["lost"] == 1
    assert counts["compact"]["target"] == 3
    assert results["compact1"]["state"] == "supported" and not results["compact1"]["target"]
    votes.popitem()
    with pytest.raises(ValueError):
        score(key, votes)
