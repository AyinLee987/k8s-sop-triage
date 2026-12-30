"""Render the public handoff comparison without prompt text, paths or log bodies."""

from pathlib import Path

from scripts import joint_handoff_score as score

h, need = score.h, score.need
TEMPLATE = Path(__file__).with_suffix(".html")
PAGE = score.DOC.with_name("JOINT_HANDOFF.html")
TOKEN = "<!--DATA-->"


def frames():
    lock = score.run.checked()
    results = score.verified()["cases"]
    need(results.keys() == lock["mapping"].keys() == lock["scenes"].keys())
    out = {}
    for case, arms in results.items():
        scene = lock["scenes"][case]
        need(set(arms) == {"O", *lock["mapping"][case].keys()})
        public = {}
        for arm, rows in arms.items():
            expected = "O" if arm == "O" else lock["mapping"][case][arm]
            need(rows["source"] == expected)
            copies = rows["copies"]
            need(len(copies) == (1 if arm == "O" else 2))
            reports = []
            for v in copies:
                need(len(v["causes"]) == (2 if case.startswith("FL08") else 1))
                need(len(v["extra"]) == 2)
                reports.append(
                    {
                        k: v[k]
                        for k in (
                            "status",
                            "extra",
                            "causes",
                            "shipping",
                            "refs",
                            "lines",
                        )
                    }
                )
            public[arm] = {"source": expected, "copies": reports}
        out[case] = {"cpu": scene["cpu"], "events": scene["events"], "arms": public}
    return {"focus": score.src.PRIMARY, "cases": out}


def render(doc):
    template = TEMPLATE.read_text(encoding="utf8")
    need(doc and template.count(TOKEN) == 1)
    return template.replace(TOKEN, h.encode(doc).replace("<", r"\u003c"))


if __name__ == "__main__":
    PAGE.write_text(render(frames()), encoding="utf8", newline="\n")
