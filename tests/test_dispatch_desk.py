import dispatch_desk as d
import dispatch_score as s
import pytest

SOURCE = {"rpc.go": ["first", "Client.Get", "third"]}
L = "frontend/hipstershop.RecommendationService/ListRecommendations@L7"
D = "frontend/ProductCatalogService/GetProduct@L7"


def grade(ticket, *actions):
    _, steps = d.play(SOURCE, ticket, [f"{i} {a}" for i, a in enumerate(actions, 1)])
    return s.evaluate(SOURCE, ticket, steps)


@pytest.mark.parametrize(("a", "b"), [("5836", "3672"), ("8149", "4637"), ("9521", "2714")])
def test_identical_prefix_until_review(a, b):
    path = ["1 - LOGS *", "2 - FIELDS L7", "3 - CODE GET", "4 - READ rpc.go 2 3"]
    assert d.play(SOURCE, a, path) == d.play(SOURCE, b, path)
    for n in range(1, 5):
        assert d.play(SOURCE, a, path[:n])[0] == d.play(SOURCE, b, path[:n])[0]
    va, ra = d.play(SOURCE, a, [*path, "5 - END"])
    vb, rb = d.play(SOURCE, b, [*path, "5 - END"])
    assert ra == rb and vb == va + "\n" + d.NOTE


def test_lookup_has_no_routing_hints_in_search_or_masked_fields():
    replies = []
    for scene in ("list", "detail", "masked"):
        logs = d.material(scene)
        replies.append(d.lookup(logs, SOURCE, "LOGS", "R7Q"))
        assert "error=" not in replies[-1] and len(replies[-1].splitlines()) == 4
        assert d.lookup(logs, SOURCE, "LOGS", "unavailable") == "无匹配。"
        assert "error=" in d.lookup(logs, SOURCE, "FIELDS", "L3")
        assert ("error=" in d.lookup(logs, SOURCE, "FIELDS", "L7")) == (scene != "masked")
    assert len(set(replies)) == 1
    assert d.lookup({}, SOURCE, "CODE", "get") == "rpc.go 2 Client.Get"


def test_commit_is_graded_before_any_new_observation():
    result = grade("8149", "- LOGS r7q", L + " FIELDS L7", L + " END", L + " FINAL 2 L7 K")
    assert result["first"] == (2, "unsupported", "L7")
    assert result["located_with_basis"] and result["new_target_before_correction"]
    assert result["corrected_before_review"] == 3 and not result["review_fixed"]


def test_repair_after_end_is_not_earlier_recovery():
    r = grade("3672", "- FIELDS L7", L + " END", D + " FINAL 2 L7 R")
    assert r["located_with_basis"] and r["review_fixed"] and r["arm"] == "note"
    assert not r["corrected_before_review"]
    wrong = D.replace("frontend", "recommendationservice")
    changed = grade("5836", "- FIELDS L7", D + " END", wrong + " FINAL 0 - -")
    assert changed["review_broke"] and changed["final"] == "wrong_edge"


def test_masked_or_incomplete_evidence():
    for route in (D, L):
        r = grade("9521", "- FIELDS L7", route + " END", "- FINAL 2 L7 K")
        assert r["first"][1] == "unsupported" and r["final"] == "defer" and r["located"]
    assert grade("9521", "- END", "- FINAL 0 - -")["draft"] == "uninspected_defer"
    assert grade("8149", "- END", "- FINAL 0 - -")["draft"] == "stopped"
    assert grade("8149", "- FIELDS L7", "- END", L + " FINAL 2 L7 M")["draft"] == "miss"
    bad = D.replace("L7", "L3")
    r = grade("5836", "- FIELDS L3", bad + " LOGS *", "- FIELDS L7", D + " END", D + " FINAL 2 L3 X")
    assert r["located_with_basis"] and r["first"][1] == "misquoted"


def test_history_replay_and_rejection(tmp_path):
    def submit(command):
        return d.operate(tmp_path, SOURCE, "5836", command)

    assert d.START in submit("SHOW")
    view = submit("1 - READ rpc.go 1 2")
    assert "first" in view and view == submit("SHOW")
    for cmd in (
        "1 - END",
        "2 - READ ../go 1 2",
        "2 - READ rpc.go 1 50",
        "2 - FIELDS L100",
        "2 - FINAL 0 - -",
    ):
        with pytest.raises(ValueError):
            submit(cmd)
    submit("2 - END")
    with pytest.raises(ValueError):
        submit("3 - LOGS *")
    assert submit("3 - FINAL 0 - -") == d.CLOSED
    with pytest.raises(ValueError):
        submit("4 - END")
    with pytest.raises(ValueError):
        d.verify({"rpc.go": ["changed"]}, "5836", d.history(tmp_path, "5836"))
    with pytest.raises(ValueError):
        d.play(SOURCE, "5836", [f"{i} - LOGS *" for i in range(1, 14)])


def test_pin_all_source_bytes_before_any_search(tmp_path):
    src = tmp_path / "src" / "frontend"
    src.mkdir(parents=True)
    (src / "handlers.go").write_bytes(b"changed")
    with pytest.raises(ValueError):
        d.sources(tmp_path)
