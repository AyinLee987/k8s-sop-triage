"""R452. Independently vary menu order and the page that names the direct probe."""

import shutil
import subprocess
from itertools import product
from random import Random

from scripts import ping_handoff as t

h, need = t.h, t.need
SEED = 202701452
FOLDER = "order452"
DOC = t.DOC.with_name("PING_MENU.json")
DIGEST = "4c300e9c782163e4a96479c04a81faf63e7eeee9934dee7035d501b986c962a2"
CASES = ("5", "21")


def view(plan, cell):
    k, direct, pos, r = cell
    need(k in CASES and direct in ("X", "Y") and pos in (1, 2) and r in ("1", "2"))
    first = (direct == "X") == (pos == 1)
    letters = "XY" if first else "YX"
    menu = {s: "direct" if s == direct else "via" for s in letters}
    return {"items": {k: plan["items"][k]}, "menus": {k: {r: menu}}}


def collect():
    lock = t.verified()
    plan = t.prior.verified()
    random = Random(SEED)
    entries = []
    for r in ("1", "2"):
        cells = [list(c) for c in product(CASES, ("X", "Y"), (1, 2), [r])]
        random.shuffle(cells)
        for cell in cells:
            job = [cell[0], r, "A"]
            prompt, config, tag = t.make(view(plan, cell), job)
            entries.append(
                {
                    "job": job,
                    "cell": cell,
                    "input": h.digest([prompt, config, tag]),
                    "prompt": h.digest(prompt),
                }
            )
    return {
        "source": t.DIGEST,
        "version": lock["version"],
        "seed": SEED,
        "jobs": entries,
    }


def verified():
    data = h.get(DOC)
    need(data == collect() and h.digest(data) == DIGEST)
    return data


def launch(root):
    lock = verified()
    need(
        subprocess.check_output([shutil.which("codex"), "--version"], text=True).strip()
        == lock["version"]
    )
    plan = t.prior.verified()
    for i, row in enumerate(lock["jobs"], 1):
        t.execute(root / FOLDER, i, row, view(plan, row["cell"]))
