import pytest

from scripts import p0_rpc_trial as trial


def test_schedule():
    p = trial.plan(36)
    assert p == trial.plan(36)
    assert sorted(p["order"]) == list(range(36))
    assert sorted(p["branches"]) == sorted(
        [i, k] for i in range(36) for k in trial.MENU
    )
    assert all(set(menu) == set(trial.MENU) for menu in p["menus"])


def test_prompt_minimization():
    data = {"direct": "secret1", "callbacks": "secret2", "peak": "secret3"}
    answer = {"action": "peak", "keep": "BQ", "lead": "B", "reason": "SECRET"}
    prefix = [trial.step(answer, "direct", data)]
    prompt, shape = trial.request({}, trial.MENU, prefix)
    assert "secret1" in prompt and "secret2" not in prompt and "secret3" not in prompt
    assert "SECRET" not in prompt
    assert "action" not in prefix[0]
    assert shape["properties"]["action"]["enum"] == ["callbacks", "peak", "stop"]
    with pytest.raises(ValueError):
        trial.valid_result({**answer, "action": "direct"}, shape)
    with pytest.raises(ValueError):
        trial.request({}, trial.MENU, prefix * 2)
    with pytest.raises(ValueError):
        trial.final_packet({}, trial.MENU, prefix, answer)
    prefix.append(trial.step(answer, "callbacks", data))
    prompt, shape = trial.request({}, trial.MENU, prefix)
    assert "secret3" not in prompt and "secret2" in prompt
    assert shape["properties"]["action"]["enum"] == ["stop"]


@pytest.mark.parametrize("start", ["stop", "direct"])
def test_full_tree(start, tmp_path, monkeypatch):
    from scripts import p0_rpc_cards as source

    data = [
        ({"start": i}, {"direct": 1, "callbacks": [7, 8], "peak": 9}) for i in range(36)
    ]
    monkeypatch.setattr(source, "inputs", lambda: data)

    def fake(folder, prompt, shape, *, fixed_read):
        assert fixed_read
        if shape == trial.LABEL:
            assert (tmp_path / "paths.json").is_file()
            return {"result": {"location": "none", "reason": "ok"}}
        options = shape["properties"]["action"]["enum"]
        action = start if len(options) == 4 else options[0]
        return {
            "result": {"keep": "R", "lead": "R", "reason": "test", "action": action}
        }

    monkeypatch.setattr(trial, "call", fake)
    monkeypatch.setattr(trial, "verify_session", fake)
    run = trial.execute(tmp_path, audit=False)
    monkeypatch.setattr(
        trial, "call", lambda *args, **kw: pytest.fail("audit invoked model")
    )
    assert trial.execute(tmp_path) == run
    _, roots, paths, labels = run
    assert len(paths) == len(labels) == (144 if start == "stop" else 108)
    assert len(roots) == 36
    assert sum(len(x[1]["history"]) == 2 for x in paths) == 108
    (tmp_path / "round1.json").write_text("[]")
    with pytest.raises(ValueError):
        trial.execute(tmp_path)
