"""No identifiers or unselected receiver values in the offline page projection."""

import json

import pytest
import test_quote_probe_dispatch as harness
from test_quote_batch_trial import panels

from scripts import quote_explorer as explorer

logs = harness.logs


@pytest.fixture
def rendered(logs):
    return explorer.render(harness.boundary()[0], logs, panels())


def test_html_uses_verified_visible_projection_for_every_choice(rendered):
    assert "default-src 'none'" in rendered
    assert "<!--EVIDENCE-->" not in rendered
    for secret in (
        "http.req.id",
        "example-",
        "tool_call_id",
        "request error",
        "unknown service",
        "recover_both",
        "private-",
        "Unimplemented desc",
        "tap",
        "sessionStorage",
        "innerHTML",
        "fetch(",
    ):
        assert secret not in rendered
    block = rendered.split('<script id="data" type="application/json">', 1)[1].split("</script>", 1)[0]
    data = json.loads(block)
    assert [len(p["refs"]) for p in data["pages"]] == [8, 8, 8, 38, 38, 38]
    for p in data["pages"]:
        n = len(p["refs"])
        assert p["refs"] == [[i + 1, i + 2] for i in range(0, n * 2, 2)]
        for arm, s in p["screens"].items():
            assert len(s["rows"]) == {"none": 0, "first": 1, "first8": 8, "spread8": 8, "all": n}[arm]
            assert [r["row"] for r in s["rows"]] == list(range(len(s["rows"]), 0, -1))
            for claim, check in s["decisions"].items():
                ratings = [r["verdicts"][claim] for r in s["rows"]]
                assert check["yes"] == ratings.count(True) and check["no"] == ratings.count(False)
                assert check["unknown"] == n - check["yes"] - check["no"]
                assert bool(check["edit"]) == (check["no"] > 0)
    mixed = data["pages"][-1]["screens"]
    assert mixed["spread8"]["decisions"]["recovery"]["state"] == "unknown"
    assert mixed["all"]["decisions"]["recovery"]["no"] == 5
    end = data["pages"][-2]["screens"]["spread8"]
    assert [r["index"] + 1 for r in end["rows"]] == [1, 6, 11, 16, 22, 27, 32, 38]
    assert end["rows"][-1]["codes"] == ["Unimplemented", "OK", "OK", "Unimplemented"]
    assert "第 75、76 行对应补查 #2 第 1 条" in end["decisions"]["recovery"]["edit"]


def test_invalid_observations_never_enter_the_renderer(logs):
    groups = panels()
    groups[-1]["observations"][0]["case"] = "</script>"
    with pytest.raises(ValueError):
        explorer.render(harness.boundary()[0], logs, groups)


def test_even_an_unusual_projected_text_cannot_close_the_html_data_block(monkeypatch):
    token = "</script><script>unsafe()</script>"
    monkeypatch.setattr(explorer, "project", lambda *_: {"value": token})
    output = explorer.render(None, None, None)
    assert token not in output
    body = output.split('<script id="data" type="application/json">', 1)[1].split("</script>", 1)[0]
    assert json.loads(body) == {"value": token}
