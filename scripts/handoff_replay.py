"""Assemble a portable, offline comparison of only previously released public labels."""

from pathlib import Path

from scripts import handoff_change_score as score

p = score.change
h, need = p.h, p.need
TEMPLATE = Path(__file__).with_suffix(".html")
PAGE = score.DOC.with_name("HANDOFF_REPLAY.html")
TOKEN = "<!--DATA-->"


def frames():
    data = score.verified()
    raw = p.releases()
    index = {}
    for r, rows, name in (
        ("287", raw["287"]["claims"], "task"),
        ("311", h.get(p.DOC)["roots311"], "job"),
        ("313", raw["313"]["reports"], "job"),
    ):
        for row in rows:
            k, a, i = row[name]
            index[r, k, "original" if a == "O" else a, i] = row["roots"]

    out = []
    for step in data["pairs"]:
        r, k, a, i = step["job"]
        before = index[r, k, "original", 1]
        after = index[r, k, a, i]
        items = p.compare(before, after).get("items", [])
        cards = []
        for alert in step["alerts"]:
            claim = items[alert["item"] - 1]
            need(alert["change"] == claim["state"])
            cards.append([claim["old"], claim["new"], claim["state"], alert["result"]])
        truth = p.source.q.grade._truth(k[:4])
        out.append(
            {
                "job": step["job"],
                "skip": step["skip"],
                "old": before,
                "now": after,
                "cards": cards,
                "whole": step["whole"],
                "extra": step["extra"],
                "labels": [
                    [
                        t["object"]["name"],
                        t["mechanism"],
                        c["position"],
                        c["mechanism"],
                        c["credit"],
                        t["decidable"],
                    ]
                    for t, c in zip(truth, step["causes"], strict=True)
                ],
            }
        )
    need(len(out) == 126)
    return out


def render(rows):
    template = TEMPLATE.read_text(encoding="utf8")
    need(rows and template.count(TOKEN) == 1)
    return template.replace(TOKEN, h.encode(rows).replace("<", r"\u003c"))


if __name__ == "__main__":
    PAGE.write_text(render(frames()), encoding="utf8", newline="\n")
