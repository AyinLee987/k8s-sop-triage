"""R420. Screen paired slowdowns using conservative trace-level rate bounds."""

REPEATS = 199
METHODS = ("both", "outer")


def _require(ok):
    if not ok:
        raise ValueError("invalid R420 window counts")


def _count(n):
    return type(n) is int and n >= 0


def _check(window):
    req, traces, shuffle = (window[k] for k in ("requests", "traces", "shuffle"))
    for row in (req, traces):
        n, q = row["n"], row["query"]
        _require(_count(n) and _count(q) and q <= n)
        for field in METHODS:
            bounds = row[field]
            _require(len(bounds) == 2 and all(_count(x) for x in bounds))
            _require(bounds[0] <= bounds[1] <= n)
        for i in (0, 1):
            _require(row["both"][i] <= min(q, row["outer"][i]))

    # The two symptoms may belong to different requests of a single trace.
    # Intersection lower bounds therefore apply only at request level.
    for i in (0, 1):
        _require(req["query"] + req["outer"][i] - req["both"][i] <= req["n"])
    _require(req["both"][1] - req["both"][0] <= req["outer"][1] - req["outer"][0])
    _require(traces["n"] <= req["n"] and bool(traces["n"]) == bool(req["n"]))
    for a, b in zip(
        [req["query"], *req["outer"], *req["both"]],
        [traces["query"], *traces["outer"], *traces["both"]],
        strict=True,
    ):
        _require(bool(a) == bool(b) and 0 <= a - b <= req["n"] - traces["n"])

    changes, blocks, movable = (
        shuffle[k] for k in ("changed", "blocks", "exchangeable")
    )
    _require(all(_count(x) for x in (changes, blocks, movable)))
    _require(changes <= traces["n"] and movable <= blocks <= req["n"])
    _require(not changes or movable > 0)
    counts = shuffle["both"]
    _require(len(counts) == REPEATS)
    # The number of slow outer requests is invariant; their trace count need not be.
    limit = min(traces["query"], req["outer"][0])
    for n in counts:
        _require(_count(n) and n <= limit and abs(n - traces["both"][0]) <= changes)


def assess(windows):
    """A pass requires three observed hits and strictly higher trace prevalence."""
    _require(len(windows) == 2)
    for window in windows:
        _check(window)
    before, after = (w["traces"] for w in windows)
    shuffle = windows[1]["shuffle"]
    rank = (95 * REPEATS + 99) // 100
    p95 = sorted(shuffle["both"])[rank - 1]
    enough = after["n"] > 0 and 2 * shuffle["changed"] >= after["n"]

    def increased(method):
        return (
            before["n"] > 0
            and after[method][0] >= 3
            and after[method][0] * before["n"] > before[method][1] * after["n"]
        )

    return {
        "both": increased("both") and enough and after["both"][0] > p95,
        "outer": increased("outer"),
        "p95": p95,
        "enough_changes": enough,
    }


def summarize(cases):
    results = {key: assess(cases[key]) for key in sorted(cases)}
    eligible = {m: [k for k, row in results.items() if row[m]] for m in METHODS}
    return {
        "cases": results,
        "eligible": eligible,
        "advance": {m: len(eligible[m]) >= 3 for m in METHODS},
    }
