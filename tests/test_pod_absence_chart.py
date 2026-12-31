import json
import re

from scripts import pod_absence_chart as chart


def unpack(html):
    tag = '<script id="archive" type="application/json">'
    return json.loads(html.split(tag, 1)[1].split("</script>", 1)[0])


def test_standalone_public_page():
    html = chart.DOC.read_text(encoding="utf8")
    assert html == chart.render()
    assert not re.search(r"https?://|<script[^>]*\bsrc=|\bfetch\(", html)
    assert 'id="outcome" hidden' in html and 'id="reveal"' in html
    for control in ("scene", "rule", "step", "rail", "comparison"):
        assert f'id="{control}"' in html
    payload = unpack(html)
    assert payload["totals"]["scenes"] == len(payload["sites"]) == 19
    assert sum(len(site["logs"]) for site in payload["sites"].values()) == 351
    assert sum(site["calls"] for site in payload["sites"].values()) == 484
    assert set(payload["compare"]) == {"0", "1", "2", "5"}
    for rules in payload["compare"].values():
        assert set(rules) == {"A", "AK", "D", "K", "R", "none"}
        assert (rules["A"]["first"], rules["A"]["repeat"], rules["A"]["ok"]) == (
            30,
            4,
            0,
        )


def test_examples_show_both_sides_of_the_rule():
    payload = chart.frames()
    expected = {
        ("313-FV08", 22, "A"): (True, "first", 1),
        ("313-FV08", 31, "R"): (True, "repeat", 1),
        ("316-H01", 13, "K"): (True, "ok", 1),
        ("313-FL06", 24, "D"): (False, "first", 3),
    }
    assert set(map(tuple, payload["examples"])) == set(expected)
    for (scene, n, rule), result in expected.items():
        (row,) = [r for r in payload["sites"][scene]["logs"] if r["n"] == n]
        proof = row["prior"][str(row["cut"]["2"])]
        assert (rule in row["alerts"]["2"], row["result"], proof["table"]) == result
        if n == 31:
            assert proof["missing"] == 22


def test_no_lookahead_or_guessed_table_numbers():
    for site in chart.frames()["sites"].values():
        tables = set()
        earlier = {}
        for log in site["logs"]:
            for w, boundary in log["cut"].items():
                assert 0 <= boundary < log["n"]
                proof = log["prior"][str(boundary)]
                if "table" in proof:
                    tables.add(proof["table"])
                if "missing" in proof:
                    previous = earlier[proof["missing"]]
                    assert previous["result"] in ("first", "repeat")
                    assert previous["pod"] == log["pod"]
                assert chart.result.trial.alarms(proof) == log["alerts"][w]
            earlier[log["n"]] = log
        assert tables == set(site["tables"])
        assert not tables.intersection(earlier)


def test_escaped_embedded_data(monkeypatch):
    payload = {"label": "</script><script>unsafe()"}
    monkeypatch.setattr(chart, "frames", lambda: payload)
    page = chart.render()
    assert payload["label"] not in page and unpack(page) == payload
