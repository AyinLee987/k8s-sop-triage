"""Independent derivation from the reader's projections, including negative controls."""

import json
from collections import Counter
from itertools import product

import repair_priority as trial


def _seen(name, ref, calls):
    visible = {}
    expected = {
        ("S", ".spec.selector.app"): ref[0],
        ("S", ".spec.ports[0].port"): ref[1],
        ("E", ".ports[0].port"): ref[2],
    }
    for n, tool, owner, paths, values in calls:
        if owner == name:
            for path, value in zip(paths.values(), values, strict=True):
                field = tool, path
                if field in expected:
                    if value != expected[field]:
                        return "D", [n]
                    visible[field] = n
    if visible.keys() == expected.keys():
        return "M", sorted(set(visible.values()))
    return "U", []


def _ideal():
    actions, answers = {}, {}
    variants = Counter()
    for line in trial.packet("plain").splitlines()[2:]:
        k, data = line.split(" ", 1)
        item = json.loads(data)
        name, ref, calls = item["svc"], item["ref"], item["calls"]
        assert [q[0] for q in calls] == list(range(1, 7))
        for n in (0, 2):
            assert calls[n][1][0] == calls[n + 1][1][0]
        initial, _ = _seen(name, ref, calls[4:])
        successful = []
        for action in (0, 2, 4):
            candidate = [initial, max(0, action - 1), action]
            reply = json.loads(trial.follow({k: candidate}).splitlines()[-1])[k]
            answer, ids = _seen(name, ref, calls[4:] + ([reply] if reply else []))
            if answer != "U":
                successful.append((candidate, [answer, ids]))
        assert len(successful) == (1 if initial == "U" else 3)
        actions[k], answers[k] = successful[0]
        if initial == "U":
            variants[calls[actions[k][2] - 1][1][0], calls[0][1][0], answers[k][0]] += 1
    assert variants == Counter(product("SE", "SE", "DM"))
    return actions, answers


def test_choice_free_baselines_and_ceiling():
    assert trial.baselines() == {0: 4, 2: 8, 4: 8}
    actions, answers = _ideal()
    score = trial.evaluate(actions, answers)
    assert score["correct"] == score["initial"] == 12
    assert score["reads"] == score["right_retry"] == score["right_pair"] == score["gain"] == 8
    assert score["kept"] == score["stop"] == 4 and not score["invalid"]
    assert not score["extra_read"] and not score["wrong"]


def test_only_the_supplied_note_changes_and_no_new_reply_for_stop():
    def clean(arm):
        rows = []
        for line in trial.packet(arm).splitlines()[2:]:
            k, d = line.split(" ", 1)
            item = json.loads(d)
            for r in item["calls"][:4]:
                r[1] = r[1].split("。", 1)[0]
            rows.append((k, item))
        return rows

    assert clean("plain") == clean("issue") == clean("gap")
    assert not any(json.loads(trial.follow({}).splitlines()[-1]).values())
    assert trial.evaluate({}, {})["invalid"] == 12


def test_right_guess_with_wrong_evidence_or_missing_read_does_not_score():
    choices, answers = _ideal()
    key = next(k for k, v in choices.items() if v[0] == "U")
    original = choices[key]
    choices[key] = ["U", 0, 0]
    lost = trial.evaluate(choices, answers)
    assert lost["correct"] == 11 and lost["unresolved"] == 1
    choices[key] = original
    for ids in ([True], [7, 7], [4], [6, 7, 7]):
        answers[key][1] = ids
        assert trial.evaluate(choices, answers)["correct"] == 11
    choices[key] = ["U", True, 2]
    assert json.loads(trial.follow(choices).splitlines()[-1])[key] is None
