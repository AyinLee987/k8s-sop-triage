"""Validate the signed changes separately from the original refusal."""

from copy import deepcopy

import pytest

from scripts import liveness_clocks as trial


def rows():
    out = []
    for i in range(3):
        r = {
            "sample": str(i + 1),
            "wall_from_start": str(i * 60 + 0.006),
            "before": str(-i),
            "after": str(-i),
            "within": "0",
            "aux_case": "ok",
            "aux_cross": str(8 + i),
            "aux_since": "0",
            "verdict": str(i == 0),
            "issues": "since.started" if i else "",
        }
        r.update({k: str(60000 * i + j) for j, k in enumerate(trial.TIMES)})
        out.append(r)
    return out


def test_auxiliary_only_difference_does_not_trigger_old_guard():
    case = rows()
    assert trial.verify(case)[0][-1] == "pass"
    for r in case:
        r.update(aux_case="absent", aux_since="", aux_cross="")
    assert [x[-1] for x in trial.verify(case)] == [
        "pass",
        "since.started",
        "since.started",
    ]


@pytest.mark.parametrize(
    ("name", "value"),
    [
        ("before", "0"),
        ("after", "0"),
        ("aux_since", "5"),
        ("aux_cross", "-9"),
        ("issues", ""),
        ("verdict", "True"),
        ("aux_case", "invalid"),
        ("node0_start", "-1"),
        ("wall_from_start", "2"),
        ("wall_from_start", "nan"),
        ("within", "1"),
        ("sample", "1"),
    ],
)
def test_corrupt_readout(name, value):
    data = deepcopy(rows())
    data[1][name] = value
    with pytest.raises(ValueError):
        trial.verify(data)


def test_no_inferred_third_observation():
    with pytest.raises(ValueError):
        trial.verify(rows()[:2])
