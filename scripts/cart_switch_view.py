"""Export an offline view of both the complete HTTP population and missing trace bounds."""

from pathlib import Path

from scripts import cart_switch_bounds as b

TEMPLATE = Path(__file__).with_suffix(".html")
DOC = b.DOC.with_name("CART_SWITCH.html")


def payload():
    result = b.verified()
    h = b.h
    paths = b.edges.verified()
    client = h.get(b.DOC)["observations"]
    rows = []
    for rec, (post, get, total, conflicts) in zip(paths, client, strict=True):
        i, j = rec["window"], rec["seq"]
        item = {"p": post, "g": get, "total": total, "i": i, "j": j}
        if j in result["windows"][i - 1]["omitted"]:
            if conflicts:
                first = min(conflicts, key=lambda c: c[2])
                item["reason"] = [first[0], first[1], first[2], first[3], first[4]]
            else:
                item["reason"] = "invalid" if rec.get("invalid") else "outer"
        else:
            item.update(b.edges.inspect(rec["POST"], "POST"))
            item.update(b.edges.inspect(rec["GET"], "GET"))
        rows.append(item)
    return {"report": result, "rows": rows, "active": b.r.verified()["advance"]}


def render():
    template = TEMPLATE.read_text(encoding="utf8")
    data = b.h.encode(payload())
    b.need("<" not in data and template.count("__TIMES__") == 1)
    return template.replace("__TIMES__", data)


if __name__ == "__main__":
    DOC.write_text(render(), encoding="utf8", newline="\n")
