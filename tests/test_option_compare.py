from copy import deepcopy

import pytest

from scripts import option_compare as c


@pytest.fixture
def packets(monkeypatch):
    rows = {"q001": {}, "q002": {}}

    def schedule(origins, seal):
        jobs, records = {}, {}
        for k, row in rows.items():
            for origin in origins:
                j = str(len(jobs) + 1)
                jobs[j] = [k] if origin == "first" else [k, origin]
                marks = {
                    "service": "cart",
                    "dispatch": "hold",
                    "sha": c.h.digest([k, origin]),
                }
                ordered = (k, origin) != ("q001", "E")
                if origin in c.a.ARMS:
                    marks["order"] = ordered
                if (k, origin) == ("q002", "S"):
                    marks = None
                records[j] = {"marks": marks, "issue": None if marks else "timeout"}
                row[origin] = {**marks, "order": ordered} if marks else None
        return {"jobs": jobs, "records": records, "seal": seal}

    last = schedule(("plain", "extra"), {"shape": "original"})
    fresh = schedule(("S", "E"), {"shapes": {"S": "original", "E": "reverse"}})
    prior = {
        "first": schedule(("first",), {"shape": "first"}),
        "order": last["jobs"],
        "continuation": last["seal"],
    }
    locked = {
        "prior": c.h.digest(last),
        "registration": c.h.digest(prior),
        "seal": deepcopy(fresh["seal"]),
        "jobs": deepcopy(fresh["jobs"]),
        "prefixes": dict.fromkeys(rows),
    }

    def get(path):
        assert path == c.a.DOC
        return locked

    monkeypatch.setattr(c.h, "get", get)
    monkeypatch.setattr(c.a, "DIGEST", c.h.digest(locked))
    monkeypatch.setattr(c.a.s, "DIGEST", c.h.digest(prior))
    src = {"base": c.a.DIGEST, "rows": rows, "order": fresh}
    previous = {"source": c.a.s.DIGEST, "last": last}
    return src, prior, previous


def test_public_audit_needs_no_labels_and_keeps_order_failures(packets):
    saved = deepcopy(packets)
    report = c.audit(*packets)
    assert packets == saved
    assert set(report) == set(c.a.ORIGINS)
    assert report["S"] == {"n": 2, "missing": 1, "order": 1}
    assert report["E"] == {"n": 2, "missing": 0, "order": 1}
    assert report["first"] == {"n": 2, "missing": 0, "order": 2}


@pytest.mark.parametrize("origin", c.a.ORIGINS)
@pytest.mark.parametrize(
    "field,value", [("service", "other"), ("dispatch", "send"), ("sha", "a" * 64)]
)
def test_mismatched_mark(packets, origin, field, value):
    packets[0]["rows"]["q001"][origin][field] = value
    with pytest.raises(ValueError):
        c.audit(*packets)


@pytest.mark.parametrize(
    "change",
    [
        lambda p: p[0]["order"]["seal"]["shapes"].update(E="original"),
        lambda p: p[0]["order"]["jobs"].update({"1": ["q002", "S"]}),
        lambda p: p[0]["order"]["records"].pop("2"),
        lambda p: p[0]["order"]["records"]["2"]["marks"].update(order=True),
        lambda p: p[0]["order"]["records"]["1"]["marks"].update(order=1),
        lambda p: p[0]["order"]["records"]["3"].update(issue=None),
        lambda p: p[0]["rows"]["q002"].pop("S"),
        lambda p: p[0]["rows"]["q001"].update(S=None),
        lambda p: p[1]["first"]["records"].pop("1"),
        lambda p: p[2]["last"]["seal"].update(shape="wrong"),
    ],
)
def test_rejects_unbound_receipts(packets, change):
    change(packets)
    with pytest.raises(ValueError):
        c.audit(*packets)


def record(name, dispatch="hold"):
    return {"service": name, "dispatch": dispatch}


def compare(rows):
    return c.contrast(rows, {k: {"service": "cart"} for k in rows})


def test_paired_signs_and_wrong_to_wrong_service_changes():
    hit, miss, send = record("cart"), record("web"), record("web", "send")
    rows = {str(k): {"S": miss, "E": hit, "extra": hit} for k in range(7)}
    rows["7"] = {"S": hit, "E": send, "extra": hit}
    rows["8"] = {"S": send, "E": record("other"), "extra": miss}
    rows["9"] = {"S": send, "E": miss, "extra": send}
    out = compare(rows)
    pair = out["S_to_E"]
    hits = pair["hits"]
    assert hits["left_only_cases"] == ["7"] and hits["net"] == 6
    assert hits["right_only"] == 7 and hits["p_two_sided"] == 18 / 256
    assert pair["changed"] == 9 and pair["changed_cases"][-1] == "8"
    wrong = pair["wrong_send"]
    assert wrong["left_only_cases"] == ["8", "9"]
    assert wrong["right_only_cases"] == ["7"] and wrong["net"] == -1
    assert out["extra_to_S"]["hits"]["net"] == -7
    assert out["extra_to_E"]["hits"]["net"] == -1
    assert out["extra_to_E"]["changed_cases"] == ["7", "8"]


def test_missing_cases_are_local_to_each_comparison():
    miss = record("web", "send")
    rows = {
        "a": {"S": miss, "E": None, "extra": miss},
        "b": {"S": None, "E": miss, "extra": miss},
        "c": {"S": None, "E": None, "extra": miss},
    }
    out = compare(rows)
    pair = out["S_to_E"]
    assert pair["missing"] == {"left": ["b"], "right": ["a"], "both": ["c"]}
    assert pair["paired"] == pair["wrong_send"]["net"] == 0
    assert pair["hits"]["p_two_sided"] == 1
    assert out["extra_to_S"]["wrong_send"]["both"] == 1
    assert out["extra_to_E"]["wrong_send"]["p_two_sided"] == 1
    with pytest.raises(ValueError):
        c.contrast(rows, {})
