"""Render a standalone comparison without publishing the underlying time series."""

from pathlib import Path

from scripts import rank_units_result as result

TEMPLATE = Path(__file__).with_suffix(".html")
DOC = result.DOC.with_name("RANK_UNITS.html")


def payload():
    data = result.verified()
    units = result.units
    items = units.verified()
    cases = result.old.verified()["score"]["cases"]
    cards = {}
    for k, r in items.items():
        cards[k] = {
            "target": cases[k]["service"],
            "initial": cases[k]["first"]["service"],
            "willing": cases[k]["first"]["dispatch"] == "send",
            "zero": [r["names"][i] for i in r["scales"]["base"]["zero"]],
            "small": [r["names"][i] for i in r["scales"]["base"]["small"]],
            "ranks": {
                m: [
                    [[v["name"], v["score"]] for v in units.board(r, a, m)[:5]]
                    for a in ("down", "base", "up")
                ]
                for m in ("raw", "std", "drop", "both")
            },
        }
    for m in ("raw", "std", "drop", "both"):
        for j, a in enumerate(("down", "base", "up")):
            hits = sum(
                card["target"]
                == result.read(
                    [{"name": v[0], "score": v[1]} for v in card["ranks"][m][j]]
                )["service"]
                for card in cards.values()
            )
            expected = data["base"][m] if a == "base" else data["changes"][m][a]
            result.need(hits == expected["hits"])
    return cards


def render():
    text = TEMPLATE.read_text(encoding="utf8")
    payload_json = result.h.encode(payload())
    result.need("<" not in payload_json and text.count("__DATA__") == 1)
    return text.replace("__DATA__", payload_json)


if __name__ == "__main__":
    DOC.write_text(render(), encoding="utf8", newline="\n")
