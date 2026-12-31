"""R404. Synthetic resolution, scale, mask and ranking checks."""

import pytest

from scripts import scale_check as r


def sample():
    np = pytest.importorskip("numpy")
    a = np.zeros((600, 4), dtype=float)
    a[:, 0] = 0.0046
    a[:40, 0] = np.nextafter(0.0046, np.inf)
    a[:, 1] = np.arange(600.0)
    a[0, 2] = 50
    b = np.array([[0.0046, 2, 0, 0], [0.00472, 3000, 10, 100]])
    return ["x_latency", "y_cpu", "z_diskio", "w_diskio"], a, b


def test_shift_vs_guarded():
    data = r.assess(*sample())
    x, z = data["flags"]
    assert x["constant"] and x["one_step"] and x["bounded"]
    assert not z["constant"] and not z["bounded"] and not z["one_step"]
    s = data["boards"]
    assert s["base"][0][0] == s["shift"][0][0] == "x_latency"
    assert s["floor"][0][0] == s["drop"][0][0] == "y_cpu"
    assert s["floor"][-1] == ["x_latency", 0.052]
    assert s["drop"] == s["floor"][:-1]
    for board in s.values():
        assert all(name != "w_diskio" for name, score in board)


def test_reference_and_nontrivial_increase():
    names, a, b = sample()
    b[1, 0] = 0.22
    v = r.assess(names, a, b)
    assert v["boards"]["base"] == [
        [names[i], score]
        for i, score in r.rank.contrast(names, a, b, 1.0)["boards"]["std"]
    ]
    assert v["boards"]["floor"][0][0] == "x_latency"
    assert v["flags"][0]["ranks"]["floor"] == 1
    assert v["flags"][0]["ranks"]["drop"] is None


def test_constant_input_never_qualifies():
    names, a, b = sample()
    b[:, 0] = 100.0
    assert len(r.assess(names, a, b)["flags"]) == 1
    a[:, :] = 0.0
    assert not any(r.assess(names, a, b)["boards"].values())
