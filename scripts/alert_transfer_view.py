"""Render the untouched A1 dispatch beside first-burst votes."""

from pathlib import Path

from scripts import alert_transfer_result as r


def render():
    rows = r.d.verified()["rows"]
    payload = {
        "cases": r.t.verified()["cases"],
        "labels": r.verified()["labels"],
        "prior": {k: v["A1"] for k, v in rows.items()},
    }
    template = Path(__file__).with_suffix(".html").read_text(encoding="utf8")
    text = r.h.encode(payload)
    r.need(template.count("__DATA__") == 1 and "<" not in text)
    return template.replace("__DATA__", text)


if __name__ == "__main__":
    r.t.DOC.with_suffix(".html").write_text(render(), encoding="utf8", newline="\n")
