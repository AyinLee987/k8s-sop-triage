"""Project a verified pair of currency citations into a bounded, identity-free review card."""

from __future__ import annotations

from triage import currency_draft, currency_timing, log_pages, trajectory


def _points(raw, trace, note):
    params = {}
    events = log_pages.reviewed_events(raw, trace, params)
    chosen = {note[key]["call"]: key for key in ("frontend", "checkout", "currency")}
    found = {}
    services = ("frontend", "checkoutservice", "currencyservice")
    for event, body, footer, _ in log_pages.validated_pages(raw, events, params, services):
        n = event["call"]
        if n not in chosen:
            continue
        name = chosen.pop(n)
        rows = currency_timing._read(body, params[n], footer, event["service"])
        found[name] = {row.number: row.time for row in rows}
    if chosen:
        raise ValueError("missing source page")
    return found


def card(raw):
    """Use only allowlisted events. Do not export free text, paths, wall clocks, or request IDs."""
    if currency_draft.plan(raw) is None:
        return None
    trace = trajectory.review(raw)
    note = currency_timing.inspect(raw, trace)
    points = _points(raw, trace, note)
    order, home = note["order_lines"], note["home_lines"]
    checkout = note["checkout_lines"]
    before, after = note["order_gap_lines"]
    prior, last = note["home_gap_lines"]
    origin = points["frontend"][order[0]]

    def relative(service, number):
        return currency_timing._ms(points[service][number] - origin)

    fe = "frontend"
    fx = "currency"
    co = "checkout"
    events = [
        ("F1", fe, order[0], "order_start"),
        ("F2", fe, order[-1], "order_end"),
        ("F3", fe, home[0], "home_start"),
        ("F4", fe, home[-1], "home_end"),
        ("C1", co, checkout[0], "place_order"),
        ("C2", co, checkout[1], "payment_succeeded"),
        ("M1", fx, before, "conversion_succeeded"),
        ("M2", fx, after, "conversion_succeeded"),
        ("M3", fx, note["order_list_line"], "list_supported"),
        ("M4", fx, note["home_list_line"], "list_supported"),
        ("M5", fx, prior, "conversion_succeeded"),
        ("M6", fx, last, "conversion_succeeded"),
    ]
    return {
        "unit": "ms",
        "events": [
            {"ref": alias, "source": source, "event": label, "printed": relative(source, line)}
            for alias, source, line, label in events
        ],
        "scope": {
            "same_frontend_request_pairs": [["F1", "F2"], ["F3", "F4"]],
            "order_session_matches_checkout": True,
            "shared_rpc_id": False,
            "clock_offsets_known": False,
            "excerpt": True,
            "omitted_on_pages": {k: note[k]["omitted"] for k in (fe, co, fx)},
        },
        "citations": {
            # These are controlled paraphrases. The second sentence did not
            # identify the homepage, so do not silently equate it with F3.
            "home": {
                "event": "list_supported",
                "claimed_delay_ms": note["claimed_list_ms"],
                "claim": "first_appearance_after_home_start",
                "claimed_printed": round(
                    relative(fx, note["order_list_line"]) + note["order_list_to_claim_ms"], 6
                ),
            },
            "order": {
                "gap_ms": note["order_gap_ms"],
                "interval": ["M1", "M2"],
                "claim": "order_and_home_waiting_for_currency",
                "home_specified": False,
            },
        },
    }
