"""Compare the first observed error with the final sequence of failing quote returns."""

from __future__ import annotations

from collections import Counter
from copy import deepcopy

from experiments.business import cart_return_review, quote_recovery
from scripts import quote_inquiry_trial as trial
from scripts import quote_probe_dispatch
from triage import holmes_io, quote_inquiry, quote_outcome

# Expected observed error boundaries, known recoveries, terminal segment.
# Registration is scored separately. There is no direct measurement of a
# framework rejection when neither the interceptor nor the method ran.
_TRUTH = {
    "payment": ([], [], "unknown"),
    "recommendation": ([], [], "unknown"),
    "interceptor": (["without_method"], [], "without_method"),
    "handler": (["method_return"], [], "method_return"),
    "after": (["method_to_dispatch"], [], "method_to_dispatch"),
    "client": (["after_inner_client"], [], "after_inner_client"),
    "recover_both": (["method_return", "after_inner_client"], ["server"], "after_inner_client"),
    "ok": ([], [], "none"),
    "recover_server": (["method_return"], ["server"], "none"),
    "recover_client": (["method_return"], ["client"], "none"),
    "recover_after": (["method_to_dispatch"], ["client"], "none"),
}


def _require(ok):
    if not ok:
        raise ValueError("unverified recovery comparison")


def _next(arm, selected, pages):
    if arm == "first":
        return quote_inquiry.propose(selected, pages)
    if arm == "terminal":
        return quote_outcome.propose(selected, pages)
    if arm == "separate":
        return next((p for p in quote_inquiry.PAGES if p not in pages), None)
    _require(arm == "combined")
    return None if pages else "all"


def _investigate(session, read, arm):
    session.frontend()
    first = deepcopy(session.messages)
    selected = quote_inquiry.target(first)
    pages = {}
    outcomes = []
    if selected:
        for _ in range(3):
            page = _next(arm, selected, pages)
            if page is None:
                break
            _require(page not in pages)
            pages[page] = session.probe({"request": selected.request, "page": page}, read)
            view = quote_inquiry.observations(selected, pages)
            note = quote_outcome.inspect(view)
            _require(note is not None)
            outcomes.append((note, trial._bytes(session)))
    _require(session.reads == len(pages) + 1 == len(session.history))
    _require(holmes_io._same_json(first, session.messages[:2]))
    return first, outcomes


def _score(traces, budget):
    total = Counter(
        reads=0,
        bytes=0,
        terminal=0,
        unknown=0,
        incorrect=0,
        events=0,
        recovered=0,
        other_receiver=0,
        success_reads=0,
        complete=0,
    )
    for name, path in traces.items():
        expected, recovered, terminal = _TRUTH[name]
        used = path[:budget]
        total["reads"] += len(used)
        total["bytes"] += sum(size for _, size in used)
        if terminal == "none":
            total["success_reads"] += len(used)
            continue
        if not used:
            total["unknown"] += 1
            continue
        note = used[-1][0]
        actual = note["terminal"]
        if actual == "unknown":
            total["unknown"] += 1
        else:
            total["terminal" if actual == terminal else "incorrect"] += 1
        _require(set(note["events"]) <= set(expected) and set(note["recoveries"]) <= set(recovered))
        total["events"] += len(note["events"])
        total["recovered"] += len(note["recoveries"])
        other = note["reach"] == "unregistered"
        if other:
            _require(name in ("payment", "recommendation") and note["registered"] == name + "service")
            total["other_receiver"] += 1
        total["complete"] += int(
            note["events"] == expected
            and note["recoveries"] == recovered
            and actual == terminal
            and (other if terminal == "unknown" else True)
        )
    return dict(total)


def measure(api, logs, rows):
    baseline = {}
    strategies = {}
    dispatches = Counter(frontend=0, probes=0)
    shortcut = {}
    for arm in ("first", "terminal", "separate", "combined"):
        traces = {}
        for envelope in rows:
            session = quote_probe_dispatch.Session(api, logs, envelope["lines"])
            visible, observed = _investigate(session, trial._reader(envelope), arm)
            name = envelope["observation"]["case"]
            _require(name in _TRUTH and name not in traces)
            traces[name] = observed
            ok = _TRUTH[name][2] == "none"
            _require(holmes_io._same_json(visible, baseline.setdefault(ok, visible)))
            dispatches["frontend"] += 1
            dispatches["probes"] += len(observed)
        _require(traces.keys() == _TRUTH.keys())
        if arm == "first":
            shortcut = {
                name: path[-1][0]["events"][0]
                for name, path in traces.items()
                if path and path[-1][0]["events"]
            }
        scores = [_score(traces, n) for n in range(4)]
        _require(all(not v["incorrect"] and not v["success_reads"] for v in scores))
        if arm in ("combined", "separate"):
            _require(scores[-1]["complete"] == 7)
        strategies[arm] = scores
    _require(not api.counts.errors and not api.counts.backend_calls)
    # Demonstrate the failure mode of *interpreting* the first observed
    # event as terminal. Never use this shortcut to draft a report.
    wrong = sum(guess != _TRUTH[name][2] for name, guess in shortcut.items())
    hidden = masked = 0
    for row in rows:
        obs = row["observation"]
        note = quote_outcome.inspect(cart_return_review.project(obs, bound=True, single=True))
        _require((note["events"], note["recoveries"], note["terminal"]) == _TRUTH[obs["case"]])
        if obs["http"] == 200:
            hidden += int(bool(note["events"]))
        else:
            masked += int(bool(note["recoveries"]))
    return {
        "dispatches": dict(dispatches),
        "controls": {
            "failed": sum(t != "none" for _, _, t in _TRUTH.values()),
            "known_terminal": sum(t not in ("unknown", "none") for _, _, t in _TRUTH.values()),
            "failed_with_recovery": masked,
            "first_event_guesses": len(shortcut),
            "first_event_not_terminal": wrong,
            "successful": sum(t == "none" for _, _, t in _TRUTH.values()),
            "success_with_internal_failure": hidden,
        },
        "budgets": [0, 1, 2, 3],
        "strategies": strategies,
    }


def run(source, logs_source, frontend, repeats=1):
    return trial._repeat(source, logs_source, frontend, repeats, quote_recovery.capture, measure)


def main(argv=None):
    trial._main(argv, __doc__, run)


if __name__ == "__main__":
    main()
