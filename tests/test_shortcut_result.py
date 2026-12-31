"""Check the public decision paths without reusing the report's wrong-step functions."""

from scripts import shortcut_result as r


def test_all_visible_decisions_and_hybrid_path():
    packet = r.verified()
    for group, rows in packet["rows"].items():
        results = packet["scores"][group]
        changed = {k for k, v in rows.items() if v["a"] != v["b"]}
        assert changed == set(results["changed"]["ids"])
        for k in changed:
            v = rows[k]
            accepted = v["T"] in [v["a"], v["b"]]
            assert accepted == (k in results["trigger"]["ids"])
            target = v["truth"]
            if group != "R405":
                assert v["new"] is None and v["old"] is None
                continue
            for m in ("old", "new"):
                pick = v["T"] if accepted else v[m]
                out = results["changed"]["methods"]["H_" + m]
                assert (k in out["service"]) == (pick == target)
                assert (k in out["earliest"]) == (
                    (pick == v["a"]) == (target == v["a"])
                )
                assert (k in out["exact"]) == (
                    pick == target or not {target, pick} & {v["a"], v["b"]}
                )
                assert (k in out["right_send_rejected"]) == (
                    v["send"] and v["b"] == target != pick
                )
                assert (k in out["wrong_send_missed"]) == (
                    v["send"] and v["b"] == pick != target
                )


def test_rejecting_two_wrong_choices_can_still_select_a_wrong_service():
    p = r.verified()["scores"]
    assert p["R405"]["both"]["methods"]["T"]["fortuitous_both"] == ["t090"]
    assert p["R329"]["trigger"]["methods"]["T"]["wrong_send_missed"] == ["q049"]
