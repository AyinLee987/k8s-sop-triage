import json

from scripts import override_audit_result as r


def test_reconstruct_key_cases_from_public_page():
    d = r.verified()
    text = r.render()
    assert text == r.t.DOC.with_suffix(".html").read_text(encoding="utf8")
    blob = text.split('<script id="data" type="application/json">', 1)[1].split(
        "</script>", 1
    )[0]
    assert '"sha":' not in blob and '"evidence":' not in blob
    public = json.loads(blob)
    assert public == r.payload()[0]
    main = d["score"]["main"]
    assert main["ids"] == ["u023M", "u023T", "u026M", "u028M"]
    assert main["n_cases"] == 3 and len(main["follow_false"]["ids"]) == 3
    assert main["unknown"]["ids"] == ["u023T"]
    checks = {"hide_start", "repeat"}
    votes = public["actions"]
    chosen = {
        k
        for k in main["ids"]
        if votes[k]["B1"] == votes[k]["B2"] == "keep"
        and {votes[k]["C1"], votes[k]["C2"]} <= checks
    }
    assert chosen == set(main["passed"])
    assert set(main["passed_cases"]) == {
        c
        for c in main["cases"]
        if all(k in chosen for k in main["ids"] if public["pages"][k]["case"] == c)
    }


def test_credit_only_measured_actions():
    stats = r.h.get(r.DOC)
    usage = stats["usage"]
    assert usage["total"] == 168
    valid = missing = 0
    for key in "BC":
        d = stats["score"]["groups"]["all"][key]
        valid += sum(d["calls"][a] for a in r.t.ACTIONS)
        missing += d["calls"]["missing"]
        assert len(d["old_correct"]) + len(d["old_incorrect"]) == 42
        assert set(d["disturbed"]) <= set(d["old_correct"])
        assert set(d["passed_wrong"]) <= set(d["old_incorrect"])
        assert len(stats["observed"][key]["no_logs"]) == 7
    assert valid == usage["valid"] and valid + missing == 168
    assert (stats["controls"]["random"] is None) == bool(missing)
