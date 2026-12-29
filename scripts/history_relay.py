"""R190. Offline check of the report fields forwarded by the repair prompt builder."""

import json

from scripts import history_form_score as score

h, require = score.h, score.require
LEVELS = ("native", "extra", "full")
GRADES = ("M", "W", "D")


def project(record):
    """Unit-test a formatter with inert inputs. This is not a repair-loop run."""
    from scripts.holmes_loop import build_prompt

    require(type(record) is dict)
    core = {"root_causes", "explanation"}
    extras = {"history", "notes"} & record.keys()
    require(
        len(extras) <= 1
        and record.keys() == core | extras | {"not_causes", "unexplained"}
    )
    previous = {"round": 1, "actions": [], "plan": record, "trials": []}
    msg = build_prompt("fixture", "-", 2, [previous], {"observation_error": "fixture"})
    marker = "第 1 轮你的结论："
    require(msg.count(marker) == 1)
    actual = msg.split(marker, 1)[1].split("\n", 1)[0]
    forwarded = json.loads(actual)
    require(
        forwarded.keys() == core
        and all(h.encode(record[k]) == h.encode(forwarded[k]) for k in core)
    )
    # Extend exactly the same serialized object. Keep the formatter's whitespace.
    augmented = {**forwarded, **{k: record[k] for k in extras}}
    all_fields = {**augmented, **{k: record[k] for k in ("not_causes", "unexplained")}}
    data = [forwarded, augmented, all_fields]
    sizes = [len(json.dumps(x, ensure_ascii=False)) for x in data]
    require(len(actual) == sizes[0] and all_fields == record)
    return data, [n - sizes[0] for n in sizes[1:]]


def blind(payload):
    """Keep all copied content while withholding extra column names."""
    other = [payload["explanation"]]
    for k in ("history", "notes", "unexplained"):
        other.extend(payload.get(k, []))
    other.extend(
        h.encode([r["object"], r["why"]]) for r in payload.get("not_causes", [])
    )
    return {"root": payload["root_causes"], "rest": sorted(other)}


def stats(ledger, forms, folder=score.ROOT):
    score.summarize(forms, folder)
    plan = score.design()
    require(
        type(ledger) is dict
        and ledger.keys() == {k for k, r in forms.items() if r["placement"] == "M"}
    )
    papers = h.get(folder / "HISTORY_SCREEN.json")

    def empty():
        return {
            "n": 0,
            "grade": [dict.fromkeys(GRADES, 0) for _ in LEVELS],
            "chars": [0, 0],
        }

    arms = {name: empty() for name in score.ARMS}
    total = empty()
    scenes = [set() for _ in LEVELS]
    present = set()
    for k, line in ledger.items():
        slot, arm, _ = plan[k]
        case = papers[slot]["case"]
        present.add(case)
        require(type(line) is list and len(line) == 4)
        a, b, extra, full = line
        require(a in GRADES and b in GRADES and GRADES.index(b) <= GRADES.index(a))
        require(type(extra) is int and type(full) is int and full > extra >= 0)
        require((extra > 0) == (arm in ("history", "notes")))
        require(extra > 0 or a == b)
        for j, grade in enumerate((a, b, "M")):
            if grade != "M":
                scenes[j].add(case)
        for r in (total, arms[arm]):
            r["n"] += 1
            r["chars"][0] += extra
            r["chars"][1] += full
            for counts, grade in zip(r["grade"], (a, b, "M"), strict=True):
                counts[grade] += 1
    return {
        "all": total,
        "arms": arms,
        "scenes": len(present),
        "incomplete": [sorted(g) for g in scenes],
    }


def read(folder=score.ROOT):
    return stats(
        h.get(folder / "HISTORY_RELAY.json"),
        h.get(folder / "HISTORY_FORM.json"),
        folder,
    )


if __name__ == "__main__":
    print(h.encode(read()))
