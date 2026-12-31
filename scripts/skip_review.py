"""R364. Route using only the draft, the probe panel and pre-existing TCP direction."""

from scripts import handoff_acceptance as policy

h, need = policy.h, policy.need
DOC = policy.base.DOC.with_name("SKIP_REVIEW_PLAN.json")
DIGEST = "c1bfdfa77143de24924f5bec907a5e33fb976d241eedf9ef7fa2759e3b5f294e"
ARMS = ("full", "U", "A", "B", "C")


def decide(original, targets, signal):
    anchor = policy.mapping(original)
    target = targets[0] if len(targets) == 1 else None
    need(
        signal is None
        or (
            target is not None
            and signal[0] == target
            and signal[1] in ("network", "app")
        )
    )
    kind = anchor.get(target) if anchor and target else None
    direction = signal[1] if signal else None
    eligible = bool(anchor and target)
    unresolved = eligible and kind in (None, "unknown")
    contrary = bool(direction and {kind, direction} == {"network", "app"})
    skip = bool(direction and kind == direction)
    return {
        "target": target,
        "claim": kind,
        "direction": direction,
        "send": {
            "full": True,
            "U": eligible,
            "A": unresolved,
            "B": unresolved or contrary,
            "C": eligible and not skip,
        },
    }


def load():
    rows = {}
    for era, scenes, labels, lock, _ in policy.sources():
        for k, item in scenes.items():
            # The mapping specifies what was scheduled before review, not whether a draft succeeded.
            requested = {"316": "F", "318": "G"}.get(era, "C")
            arm = (
                lock["mapping"][k].get(requested)
                if era in ("316", "318")
                else requested
            )
            old = labels[k, *policy.ORIGINAL]
            targets = policy.probes.choose(item["probe"]["rows"], "slow")
            route = None
            tcp = "unavailable"
            if era == "318":
                links = item["connections"]
                raw = policy.jitter.audit.route(targets, links)
                need(raw == item["simple"])
                both = all(links[w] is not None for w in policy.jitter.audit.WINDOWS)
                need((arm is not None) == both)
                if both:
                    tcp = "no_direction" if raw is None else "directed"
                if raw is not None:
                    route = (raw[0], {"path": "network", "service": "app"}[raw[1]])
            selection = decide(old, targets, route)
            if arm is None:
                selection["send"] = dict.fromkeys(ARMS, False)
            rows[era + "-" + k] = {
                "arm": arm,
                "tcp": tcp,
                "original": old,
                "probe": targets,
                **selection,
            }
    need(len(rows) == 19 and sum(r["arm"] is not None for r in rows.values()) == 18)
    return {"sources": policy.INPUTS, "rows": dict(sorted(rows.items()))}


def verified():
    plan = h.get(DOC)
    need(h.digest(plan) == DIGEST == h.digest(load()))
    return plan["rows"]
