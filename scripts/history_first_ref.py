"""Reference coordinates for the earliest visible wording, withheld from R191 prompts."""

from scripts import history_links as links
from scripts.history_first import h, require

# Body coordinates are zero-based Unicode character offsets, half open.
FIRST = {"12": (6414, "次要根因"), "13": (3711, "次因"), "34": (3635, "次因")}


def check(papers, folder):
    screen = h.get(folder / "HISTORY_SCREEN.json")
    links.compare(screen, folder / "HANDOFF_ROUTES.csv")
    marked = {
        s for s, row in screen.items() if any(m[1] == "secondary" for m in row["match"])
    }
    require(marked == FIRST.keys() and papers.keys() == screen.keys())
    for slot, (offset, word) in FIRST.items():
        require(papers[slot]["body"].find(word) == offset)
    for slot, (_, index) in links.REVEAL.items():
        require(papers[slot]["list"][index - 1]["role"] == "secondary")
    return True
