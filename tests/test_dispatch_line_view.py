"""Synthetic R430 decisions and provenance. No prompts or live answers."""

import json
from types import SimpleNamespace

import scripts
from scripts import dispatch_line_score as score
from scripts import dispatch_line_view as view


def example(key="FL04"):
    name = "productcatalogservice"
    dispatch = {name: ["dispatch", "app", 1001], "frontend": ["dispatch", "cpu", 110]}
    watch = {name: ["watch", "network", 1001]}
    second = {name: ["watch", "app", 1001]}
    early = {"S": [dispatch, dispatch], "A": [watch, second]}
    late = {"S": [None, {}], "A": [{name: ["exclude", "unknown", 2]}, {}]}
    case = {"E": early, "L": late}
    truth = {name: "network", "frontend": "cpu", "cartservice": "app"}
    result = score.evaluate({key: case}, {key: truth})
    sources = {1001: ["logs", 2, 1, 4], 110: ["panel", 110], 2: ["ticket", 2]}
    plan = {"jobs": {}, "points": {}}
    run = {"entries": {}}
    for phase, batch in case.items():
        plan["points"][key + phase] = {
            "pages": 7 if phase == "E" else 21,
            "lines": 125,
            "source": "private",
        }
        for model, reads in batch.items():
            for i in (2, 1):
                j = phase + model + str(i)
                v = reads[i - 1]
                plan["jobs"][j] = [key, phase, model, str(i)]
                run["entries"][j] = {
                    "choices": v,
                    "issue": "reference" if v is None else "",
                    "origins": {
                        s: sources[line] for s, (_, _, line) in (v or {}).items()
                    },
                    "receipt": "private",
                }
    return plan, run, result


def payload(html):
    assert "default-src 'none'" in html and "src=" not in html
    assert "__DATA__" not in html and "private" not in html
    return json.loads(html.split('id="data">', 1)[1].split("</script>", 1)[0])


def test_render_joins_by_key_and_read_number(monkeypatch):
    plan, run, result = example()
    for name, content in [
        ("dispatch_line_result", {"score": result}),
        ("dispatch_lines", plan),
        ("dispatch_line_run", run),
    ]:
        monkeypatch.setattr(
            scripts, name, SimpleNamespace(verified=lambda v=content: v), raising=False
        )
    d = payload(view.render())
    early = d["cases"]["FL04"]["E"]
    name = "productcatalogservice"
    assert early["S"][0][name] == ["dispatch", "app", 1001, ["logs", 2, 1, 4]]
    assert early["S"][1]["frontend"][-1] == ["panel", 110]
    assert [a[name][1] for a in early["A"]] == ["network", "app"]
    assert early["rows"][name]["S"]["strict"]
    assert early["rows"][name]["S"]["wrong"]
    assert early["rows"]["frontend"]["S"]["alert"] == "unlisted"
    assert d["summary"]["S"]["strict"]["caught"] == 1
    assert d["summary"]["S"]["broad"]["disturbed"] == 1


def test_omission_invalid_and_injected_services_stay_distinct():
    d = payload(view._page(*example()))
    early, late = (d["cases"]["FL04"][p] for p in "EL")
    assert early["rows"]["cartservice"]["S"]["action"] == "unlisted"
    assert early["rows"]["cartservice"]["truth"] == "app"
    assert late["S"] == [{"issue": "reference"}, {}]
    assert late["rows"]["cartservice"]["S"]["action"] == "invalid"
    assert late["A"][0]["productcatalogservice"][-1] == ["ticket", 2]
    assert late["rows"]["productcatalogservice"]["A"]["action"] == "variable"
