"""R330 exploratory audit of reader-only suggestions after the formal result was closed."""

from scripts import option_view as view


def readout(item):
    if not item:
        return None
    a, b = item["votes"]
    if a and a == b and item["dispatch"] == "hold" and a != item["service"]:
        return a
    return None


def describe(cases):
    rows = {}
    for a in ("S", "E"):

        def served(row, arm=a):
            record = row["entries"][arm]
            return record and record["service"]

        selected = [k for k, v in cases.items() if readout(v["entries"][a])]
        hits = sum(served(v) == v["target"] for v in cases.values())
        gain = [
            k
            for k in selected
            if served(cases[k]) != cases[k]["target"]
            and readout(cases[k]["entries"][a]) == cases[k]["target"]
        ]
        loss = [k for k in selected if served(cases[k]) == cases[k]["target"]]
        rows[a] = {
            "n": len(cases),
            "before": hits,
            "selected": selected,
            "gain": gain,
            "loss": loss,
            "after": hits + len(gain) - len(loss),
        }
    ids = sorted(set(rows["S"]["selected"]) | set(rows["E"]["selected"]))

    def grouped(k):
        row = cases[k]
        first = row["entries"]["first"]
        if first is None:
            return "missing"
        if first["service"] == row["target"]:
            return "initially_correct"
        if readout(first) == row["target"]:
            return "already_flagged"
        return "other"

    return {
        "sources": rows,
        "cases": ids,
        "outside_development": [k for k in ids if not cases[k]["known"]],
        "status": {k: grouped(k) for k in ids},
    }


if __name__ == "__main__":
    print(view.h.encode(describe(view.frames()["cases"])))
