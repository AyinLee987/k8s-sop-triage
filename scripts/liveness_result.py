"""R352. Score named services only and verify which read-only evidence was cited."""

from scripts import liveness_score as score
from scripts import liveness_sessions as sessions
from scripts import rpc_result as usage

p, h, need = sessions.p, sessions.h, sessions.need
DOC = p.DOC.with_name("LIVENESS_RESULTS.json")
DIGEST = "8e07029358bb267b09798633ed0ccb5c958af8c752ed454ef9eebaa97eb4c190"


def public():
    left = h.get(p.archive.DOC)
    right = h.get(p.old.LOCK)
    need(h.digest(left) == p.archive.DIGEST and h.digest(right) == p.old.LOCK_DIGEST)
    records = p.verified()
    archives = {**left["cases"], **right["observations"]}
    need(archives.keys() == records.keys())
    probes = {}
    for k, v in records.items():
        probe = archives[k]["probe"]
        need(h.digest(probe) == v["probe"] and len(probe["rows"]) == v["rows"])
        need(
            v["rules"]
            == {
                key: p.s.audit.route.choose(
                    probe["rows"] if v["available"] else [], key
                )
                for key in ("failed", "slow")
            }
        )
        probes[k] = probe
    return probes


def citations(block, probes, meta):
    out = {}
    for (k, code), value in p.intake.feedback.marks(block["part"]):
        arm = code[0]
        pairs = []
        if value is None:
            out.setdefault(k, {})[code] = None
            continue
        for name, n in value["refs"].items():
            need(n in sessions.usable(meta[k], arm))
            if n < p.PANEL:
                mode = meta[k]["kinds"][n - 1]
            else:
                r = probes[k]["rows"][n - p.PANEL]
                if r["service"] != name:
                    mode = "other_service"
                elif r["status"] == "failed":
                    mode = "failure"
                elif arm == "C" and r["status"] == "ok":
                    mode = "duration"
                else:
                    mode = "counts"
            pairs.append([name, n, mode])
        out.setdefault(k, {})[code] = pairs
    return out


def decision(comparison, opportunity):
    """Keep the overall safeguards. Do not borrow a restored double case for a single-case claim."""
    double = (
        not opportunity["single_exploration"]
        and comparison["double"]["gates"]["two_cases"]
    )
    return {
        "eligible_double": double,
        "advance": comparison["advance"] and (double or comparison["single"]["passed"]),
    }


def assemble(block):
    plan = sessions.verified()
    meta = p.verified()
    truth = sessions.labels(meta)
    picks = sessions.selections(block, plan)
    rules = {k: r["rules"] for k, r in meta.items()}
    comparison = score.evaluate(picks, truth, rules)
    opportunity = plan["screen"]
    return {
        "plan": sessions.DIGEST,
        "block": block,
        "cost": usage.cost(block),
        "refs": citations(block, public(), meta),
        "scores": comparison,
        **decision(comparison, opportunity),
    }


def verified():
    data = h.get(DOC)
    need(h.digest(data) == DIGEST == h.digest(assemble(data["block"])))
    return data


if __name__ == "__main__":
    result = verified()
    print(result["cost"])
    for group in ("all", "single", "double", "network", "no_network", "cpu"):
        counts = result["scores"][group]
        print(
            group,
            counts["n"],
            {
                a: (v["exact"], v["extra"], v["cpu_hits"])
                for a, v in counts["arms"].items()
            },
        )
    print(result["scores"]["all"]["vs"]["B"], result["advance"])
