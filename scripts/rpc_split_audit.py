"""R328. Verify the dedicated operator and on-disk measurements before any fork."""

import hashlib
import re

from experiments.business import rpc_split_fixture as fixture
from scripts import jitter_audit as previous

h, need = previous.h, previous.need
FOLDER = "isolated328"
CASES = tuple(fixture.CASES)
RUNNER = "40465beb24a35b7f211f8c7a650562bcd2138c4ecffa4f819cf236d141cf8b43"
OPERATOR = "cf6c52853e4fcf5a070c71b2f306d88f5bf15cf8db02accc2af8e1171fee7907"
ENTRY = "96a583438f0d0926daa42a106d39f7f760d9dd8609648e33598a979fc962ee0d"
OPERATIONS = (
    "origin",
    "bind",
    "cache",
    "blobs",
    "setup",
    "services",
    "dispose",
    "probe",
    "build",
)
FILES = (
    "control.json",
    "baseline.json",
    "instances.json",
    "measure.json",
    "obs.json",
    "timing.json",
    "containers.json",
    "metric-health.jsonl",
    "ticket.txt",
    "since",
    "until",
)


def sha(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def validate(folder):
    import json

    need(
        h.digest({k: sha(folder.parent / (k + "328.py")) for k in OPERATIONS})
        == OPERATOR
    )
    need(
        h.digest(
            {
                "entry.py": fixture.ENTRY.read_text("utf8"),
                "delays.json": json.dumps(
                    previous.jitter_delays.verified(), separators=(",", ":")
                ),
            }
        )
        == ENTRY
    )
    codes = h.get(folder / "codes.json")
    need(
        h.digest(codes) == RUNNER
        and codes == {p.name: sha(p) for p in folder.glob("*.py")}
    )
    need(h.get(folder / "probe.json")["check"])
    need(
        sum(f.stat().st_size for f in folder.rglob("*") if f.is_file()) < 512 * 1024**2
    )
    items = h.get(folder / "roster.json")
    need([r["case"] for r in items] == list(CASES))
    need(len({r["slot"] for r in items}) == len(items))
    for row in items:
        slot = row["slot"]
        need(re.fullmatch(r"x[a-f0-9]{10}", slot) and row["cluster"] == 2)
        need((folder / slot).resolve() == folder / slot)
    return items


def sealed(scene):
    meta = h.get(scene / "complete.json")
    need(meta == {n: sha(scene / n) for n in FILES})
    instances = h.get(scene / "instances.json")
    need(len(instances) == len(set(instances)) == 2)
    need(all(re.fullmatch(r"[a-f0-9]{64}", x) for x in instances))
    events = [
        s.split(" ", 1)[1] for s in (scene / "status").read_text("utf8").splitlines()
    ]
    need(events[-1] == "recovered" and not (scene / "fault.txt").exists())
    order = (
        "preflight passed",
        "healthy comparison",
        "clean_slate ok",
        "settle ok",
        "confirmed, waiting 600s",
        "first probe read",
        "collect",
        "observations paired",
        "ready",
        "restoring",
        "verify_recovered ok",
        "recovered",
    )
    need(tuple(s for s in events if s in order) == order)
    return h.digest(meta)
