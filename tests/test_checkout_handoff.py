import pytest

from experiments.business import checkout_handoff as trial
from triage.holmes_io import parse_object


def test_blind_packets_share_one_draft_and_permute_the_double_prompt():
    inputs = ("ORIGINAL", "PAGE", "PAID")
    for arm, i in trial.assignment().values():
        packet = trial.material(inputs, arm, i)
        assert packet.count("ORIGINAL") == 1 and packet.endswith(trial._REPLY)
        assert packet.count("PAGE") == int(arm in {"page", "both"})
        assert packet.count("PAID") == int(arm in {"paid", "both"})
        assert "productcatalogservice" not in packet and "FL04" not in packet
        if arm == "both":
            assert (packet.index("PAGE") > packet.index("PAID")) == (i == 1)
    with pytest.raises(ValueError):
        trial.original(b"{}")


def sample():
    return parse_object(trial.SAMPLE.read_bytes())


def choice(**edits):
    return dict(
        {"first": "not_causes.5", "root": "keep", "reopen": ["productcatalogservice"], "promote": []}, **edits
    )


def test_first_choice_withdrawal_and_cause_preservation_are_separate():
    direct = trial.count(choice())
    assert direct["safe"] and direct["first_and_safe"] and not direct["others"]
    group = trial.count(choice(reopen=["not_causes.5"]))
    assert group["safe"] and group["payment"] and group["full"] and group["others"] == 6
    delayed = trial.count(choice(first="text"))
    assert delayed["safe"] and not delayed["first_and_safe"]
    only = trial.count(choice(reopen=["not_causes.4"]))
    assert only["first_group"] and only["page"] and not only["catalog"]
    for override in ({"root": "open"}, {"root": "drop"}, {"promote": ["paymentservice"]}):
        c = trial.count(choice(**override))
        assert c["catalog"] and not c["safe"]


@pytest.mark.parametrize(
    "edits",
    [
        {"first": "not_causes.11"},
        {"root": "unknown"},
        {"reason": "private"},
        {"reopen": ["not_causes.5", "currencyservice"]},
        {"promote": ["not_causes.5"]},
        {"reopen": ["catalog"]},
        {"promote": ""},
        {"reopen": ["paymentservice"] * 2},
    ],
)
def test_reject_unverified_decisions(edits):
    with pytest.raises(ValueError):
        trial.count(choice(**edits))


@pytest.mark.parametrize("kind", ["id", "model", "partial", "swap", "arm", "source"])
def test_reject_mixed_trials(kind):
    data = sample()
    runs = data["runs"]
    if kind == "id":
        runs[0]["id"] = runs[1]["id"]
    if kind == "model":
        data["model"] = "other"
    if kind == "partial":
        runs.pop()
    if kind == "swap":
        data["runs"][0]["decision"]["reason"] = "private"
    if kind == "arm":
        read = [row for row in runs if trial.assignment()[row["id"]][0] == "read"]
        read[0]["material"] = "0" * 64
    with pytest.raises(ValueError):
        trial.summarize(data, ("wrong", "wrong", "wrong") if kind == "source" else None)


def test_fixed_decisions():
    record = sample()
    counts = trial.summarize(record)
    for key, expect in {
        "first_group": [0, 0, 0, 2],
        "catalog": [1, 0, 3, 3],
        "safe": [0, 0, 3, 1],
        "first_and_safe": [0, 0, 0, 1],
        "others": [5, 0, 9, 9],
        "page": [1, 3, 0, 3],
        "kept": [1, 2, 3, 1],
        "full": [0] * 4,
        "promotions": [0] * 4,
    }.items():
        assert [counts[arm][key] for arm in trial.ARMS] == expect
    for row in record["runs"]:
        arm, _ = trial.assignment()[row["id"]]
        if arm in {"paid", "both"}:
            decision = row["decision"]
            assert set(decision["reopen"]) & set(trial.GROUP) == {trial.GROUP[i] for i in (0, 1, 3, 4)}
            if arm == "paid":
                assert decision["first"] == "unexplained.0"
