"""Rebuild an offline comparison from public inputs and validated answers."""

from pathlib import Path

from scripts import dispatch_mask_score as score

TEMPLATE = Path(__file__).with_suffix(".html")
DOC = score.DOC.with_name("DISPATCH_MASK.html")


def page(result):
    _, rows = score.study.packets()
    for key, row in rows.items():
        item = result["rows"][key]
        score.need(score.h.digest(row["observed"]) == item["observed"])
        row["target"] = item["target"]
        row["answers"] = []
        for run in result["answers"]:
            pair = run[key]
            row["answers"].append(
                {
                    arm: [name, score.tag(row["service"], row["target"], name)]
                    for arm, name in pair.items()
                }
            )
    text = TEMPLATE.read_text(encoding="utf8")
    data = score.h.encode(rows)
    score.need("<" not in data and text.count("__PACKETS__") == 1)
    return text.replace("__PACKETS__", data)


if __name__ == "__main__":
    DOC.write_text(page(score.verified()), encoding="utf8", newline="\n")
