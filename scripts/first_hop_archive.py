"""R398. Check the first receiver on the frozen R397 alert inputs."""

from scripts import dependency_guard as t
from scripts import first_hop as hop

h, need = t.h, t.need
DOC = t.DOC.with_name("FIRST_HOP.json")
DIGEST = "4dba8750b8c0ff9940eeafc22156c2d3b69fb533f6c9365e5052bcb4ef52250b"


def replay(progress=None):
    from scripts import first_hop_verify

    t.verified()
    q = []

    def inspect(data, names, end, ref, result):
        x = hop.extract(data, names, end, ref)
        need(x["invisible"] == (x["pick"] not in result["alarm"]["seen"]))
        first_hop_verify.check(data, names, end, ref, x)
        q.append(x)

    existing = t.replay(check=inspect, progress=progress)
    need(h.digest(existing) == t.DIGEST)
    return {"source": t.DIGEST, "events": dict(zip(existing["events"], q, strict=True))}


def verified():
    archive = h.get(DOC)
    need(h.digest(archive) == DIGEST and archive["source"] == t.DIGEST)
    rows = t.verified()
    need(rows.keys() == archive["events"].keys())
    for k, x in archive["events"].items():
        need(
            x["pick"] == rows[k]["pick"] and x["total"] == rows[k]["alarm"]["voter_ids"]
        )
        need(x["windows"].keys() == hop.WINDOWS.keys())
        for v in x["windows"].values():
            need(v.keys() == set(hop.STATES) and sum(v.values()) == x["total"])
        need(
            x["controls"]
            and all(sum(c["states"].values()) == c["n"] for c in x["controls"])
        )
        need(x["strict"] == (x["absent"] and all(c["pass"] for c in x["controls"])))
    return archive["events"]


if __name__ == "__main__":
    verified()
    need(replay(print) == h.get(DOC))
