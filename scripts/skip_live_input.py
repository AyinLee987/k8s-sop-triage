"""R365. Recompute the planned review routes from redacted probe and TCP observations."""

from scripts import skip_live_sessions as sessions

h, need, audit = sessions.h, sessions.need, sessions.audit
DOC = audit.skip.DOC.with_name("SKIP_LIVE_INPUT.json")
DIGEST = "916fca6c3e65397edb851f92c5dc378bd30ee942b772e4af7de840761818513e"


def route(row):
    for name, key in (("probe", "choices"), ("baseline", "before")):
        view = row[name]
        sessions.old.s.source.check_rows(view["rows"])
        need(sessions.old.s.audit.choose(view) == row[key])
    need(row["baseline"]["interval_s"] >= 165)
    need(not row["access"]["leak"])
    obs = row["observed"]
    need(row["cues"]["calls"] == obs["queries"]["calls"] <= 32)
    links = sessions.old.connections(row)
    need(row["eligible"] is (obs["passed_to_grader"] and links is not None))
    for window in sessions.old.WINDOWS:
        clock = row["clocks"][window]
        panel = row["connections"][window]
        if panel is None:
            need(clock["type"] in ("missing", "unverified"))
            continue
        need(clock["margins"]["lead"] >= 5)
        for k, bin_counts in panel.items():
            m = clock["tcp"][k]
            need(m["success"] + m["failed"] == 12)
            need(bin_counts["unknown"] >= m["failed"])
            need(m["median_ms"] == bin_counts["connect_median_ms"])
    selected = row["choices"]["slow"]
    signal = audit.old.route(selected, row["connections"])
    direction = None
    if signal:
        direction = (signal[0], {"path": "network", "service": "app"}[signal[1]])
    decision = audit.skip.decide(row["original"], selected, direction)
    need(decision == row["decision"])
    return decision


def validate(lock):
    need(lock["runner"] == audit.RUNNER and lock["operator"] == audit.OPERATOR)
    need(lock["rules"] == sessions.rules())
    cases = lock["cases"]
    need(set(cases) == set(sessions.CASES))
    for item in cases.values():
        route(item)
    names = [(k, "G") for k in sessions.CASES if cases[k]["eligible"]]
    need(lock["order"] == sessions.reorder(names, sessions.SEED))
    return lock


def verified():
    lock = h.get(DOC)
    need(h.digest(lock) == DIGEST)
    return validate(lock)


if __name__ == "__main__":
    for case, item in verified()["cases"].items():
        print(case, item["eligible"], item["decision"])
