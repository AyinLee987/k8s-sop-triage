"""The executor accepts only fixed programs. The oracle compares each slice separately."""

import pytest

from scripts import endpoint_joint_sizes as experiment
from scripts.endpoint_joint_controls import TEMPLATES, bound, params, synthetic


@pytest.mark.parametrize("expr", TEMPLATES)
def test_programs_are_fixed_and_match_the_proposals(expr):
    assert experiment.preview(expr) == params(experiment.SLICE[expr])
    assert bound(expr).params == params(experiment.MEMBER[expr])


def test_port_from_wrong_slice_is_not_accepted_even_if_the_numbers_all_occur():
    data = synthetic("full", False)
    old, new = [], []
    for row in data["items"]:
        wanted = [p["port"] for p in row["ports"]]
        members = row["endpoints"]
        name = row["metadata"]["name"]
        old.append({"name": name, "endpoints": [dict(m, ports=wanted) for m in members]})
        new.append({"name": name, "endpoints": members, "ports": wanted})
    experiment.verify(experiment.lab.NUMBER, data, old, new)
    new[0]["ports"], new[1]["ports"] = new[1]["ports"], new[0]["ports"]
    with pytest.raises(ValueError):
        experiment.verify(experiment.lab.NUMBER, data, old, new)
