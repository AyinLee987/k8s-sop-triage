"""Build the offline R328 action comparison without raw prompts, answers or labels in the agent inputs."""

from pathlib import Path

from scripts import rpc_split_score as scoring

s = scoring.s
need = s.need
TOKEN = "<!--DATA-->"
TEMPLATE = Path(__file__).with_suffix(".html")
PAGE = scoring.DOC.with_suffix(".html")


def frames():
    pages = s.verified()
    result = scoring.verified()
    cases = {}
    for k, expected in s.audit.fixture.CASES.items():
        p = pages[k]
        label = result["results"]["cases"][k]["expected"]
        need(label == expected)
        (r,) = [
            v
            for v in p["initial"]["存活检查"]["rows"].values()
            if v["service"] == s.TARGET and v["container"] == "server"
        ]
        probe = {
            "success": r["success"],
            "failed": r["failed"],
            "slow": r["成功中超过100ms次数"],
        }
        tcp = {w: None if x is None else x[s.TARGET] for w, x in p["tcp"].items()}
        cases[k] = {
            "expected": expected,
            "timing": p["timing"],
            "probe": probe,
            "tcp": tcp,
            "rows": result["rows"][k],
            "reviews": result["reviews"][k],
        }
    return {"cases": cases}


def render(data):
    text = TEMPLATE.read_text("utf8")
    need(data and text.count(TOKEN) == 1)
    return text.replace(TOKEN, s.h.encode(data).replace("<", r"\u003c"))


if __name__ == "__main__":
    PAGE.write_text(render(frames()), encoding="utf8", newline="\n")
