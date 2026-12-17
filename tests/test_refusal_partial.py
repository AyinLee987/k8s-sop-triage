"""Report mixed replies without promoting the entire wave or double-counting a shared control."""

import json
from copy import deepcopy
from itertools import permutations, product

import pytest
from test_business_refusal_field import pack, trials

from experiments.business import refusal_field as field
from triage import refusal_review


def http(ok, rejected=240):
    return {"rejected_ms": rejected, "ok_ms": list(ok)}


def tail(ms, blocks=1):
    data = trials()
    data["profile"] = "slow" if ms == 240 else "gray"
    for page in data["trials"][0].values():
        page[3]["total_us"] += ms * 1000
        page[3]["http_ms"] += ms
    data["trials"].extend(deepcopy(data["trials"][0]) for _ in range(blocks - 1))
    data["orders"] = 12 + blocks * 68
    return pack(data)


@pytest.mark.parametrize(
    "action", ["short_refusal", "short_other", "short_both", "release_background", "release_and_other"]
)
def test_exact_response_boundaries_do_not_relax_refusal_control(action):
    short = action in ("short_refusal", "short_both")
    for samples in product((0, 80, 81, 179, 180, 340), repeat=3):
        for r in (80, 81, 179, 180):
            page = http(samples, r)
            result = refusal_review.mixed_response(http([180] * 3), action, page)
            fast = sum(v <= 80 for v in samples)
            slow = sum(v >= 180 for v in samples)
            if fast in (1, 2) and (r == 80 if short else r == 180):
                assert result == {"fast": fast, "gray": 3 - fast - slow, "slow": slow}
            else:
                assert result is None


def test_require_three_originally_slow_orders_and_no_specific_user_identity():
    for values in permutations((80, 120, 300)):
        page = http(values)
        for bad in (80, 81, 179):
            assert refusal_review.mixed_response(http([bad, 180, 180]), "short_other", page) is None
            assert refusal_review.mixed_response(http([180] * 3, bad), "short_other", page) is None
        assert refusal_review.mixed_response(http([180] * 3), "short_other", page) == {
            "fast": 1,
            "gray": 1,
            "slow": 1,
        }
        for key in ("slot", "baseline", "unknown"):
            assert refusal_review.mixed_response(http([180] * 3), key, page) is None
    with pytest.raises(ValueError):
        refusal_review.mixed_response(http([180] * 3), "short_other", http([True, 81, 180]))


@pytest.mark.parametrize("ms", [120, 240])
def test_one_page_can_serve_two_investigations_without_two_sets_of_orders(ms, monkeypatch):
    d = tail(ms, blocks=2)
    raw = deepcopy(d)
    visits = []
    orig = field._valid

    def track(rows, slot):
        visits.append((id(rows), slot))
        return orig(rows, slot)

    monkeypatch.setattr(field, "_valid", track)
    old = field.compare(d)
    expected = visits.copy()
    visits.clear()
    new = field.compare(d, partial=True)
    assert visits == expected and d == raw
    mixed = new.pop("partial_by_extra_budget")
    assert new == old
    assert [s["investigations"] for s in mixed] == [6, 6, 8, 10]
    assert [s["pages"] for s in mixed] == [4, 4, 6, 6]
    assert all(row["unknown"] == 10 for row in new["by_extra_budget"])
    for item in mixed:
        n = item["pages"]
        assert (item["fast"], item["gray"], item["slow"]) == (
            2 * n,
            n if ms == 120 else 0,
            n if ms == 240 else 0,
        )
        assert len({(p["round"], p["page"]) for p in item["observations"]}) == n
    uses = next(row["uses"] for row in mixed[-1]["observations"] if row["page"] == "G100")
    assert uses == [
        {"scenario": "G110", "action": "short_refusal"},
        {"scenario": "G111", "action": "short_both"},
    ]


@pytest.mark.parametrize("problem", ["missing", "cross", "control", "invalid", "baseline"])
def test_partial_requires_checked_page_and_matching_rejection_timing(problem):
    d = tail(240)
    block = d["trials"][0]
    if problem == "missing":
        del block["G100"]
    elif problem == "cross":
        block["G100"] = block["G000"]
    elif problem == "control":
        block["G100"]["rows"][0].update(http_ms=246, total_us=240000)
    elif problem == "baseline":
        for arm in ("G110", "G111"):
            block[arm]["rows"][0].update(http_ms=120, total_us=114000)
    else:
        block["G100"]["rows"][1]["status"] = 500
    summary = field.compare(d, partial=True)["partial_by_extra_budget"][-1]
    assert summary["pages"] == 2 and summary["investigations"] == 3
    assert {s["page"] for s in summary["observations"]} == {"H010", "G010"}


def test_cli_counts_only_mixed_pages(tmp_path, capsys):
    for key, d, n in (("complete", pack(trials()), 0), ("intermediate", tail(120), 3)):
        source = tmp_path / f"{key}.json"
        source.write_text(json.dumps(d), encoding="utf8")
        output = tmp_path / f"{key}-report.json"
        field.main([str(source), "--partial", "--out", str(output)])
        payload = output.read_text(encoding="utf8")
        assert json.loads(payload) == field.compare(d, partial=True)
        assert d["batch"] not in payload
        brief = json.loads(capsys.readouterr().out)
        assert brief[-1]["pages"] == n and "observations" not in brief[-1]
    with pytest.raises(ValueError):
        field.compare(pack(trials()), partial=1)
