"""Audit selected intervals in recorded Holmes reports. Never emit payloads or identifiers."""

import csv
import re
import sys
from itertools import permutations
from typing import NamedTuple

from scripts import log_source_claims
from scripts.redecision import _records
from triage import clock_evidence as clock
from triage import holmes_io, trajectory

TERMS = {
    "S": r"ship(?:ping|order)|发货|配送|物流|运输",
    "E": r"e?mail|邮件|信箱|邮箱|发信|确认信",
    "C": r"empty[_ ]?cart|清空|清车|清购|清除|倒空",
}
# Manual text decisions, offsets anchored in the unmodified assistant reply.
# Supporting events are archive call / original body line / required marker.
TARGETS = {
    "FL02-r1": ("whole", 3603, ((22, 12, "ship_end"), (13, 27, "received"))),
    "FL02-r2": ("mixed", 9608, ((25, 7, "ship_start"), (19, 11, "received"))),
    "FL02-r3": ("payment", 9198, ((11, 8, "paid"), (31, 3, "received"))),
    "FL03-r1": ("other_mail", 3904, ((45, 3, "ship_start"), (44, 6, "sent"))),
    "FL03-r2": ("whole", 3094, ((19, 3, "ship_start"), (21, 6, "received"))),
    "FL03-r3": ("aggregate", 5573, ()),
    "FL10-r2": ("included", 2338, ()),
}


class Marker(NamedTuple):
    ns: int
    kind: str
    visible: int
    message: str | tuple


def read(raw, turn):
    params = {}
    events = trajectory.observation_events(raw, log_args=params)
    if not events:
        raise ValueError("unlinked")
    hits = {}
    cart = []
    for e, rows, footer, _, multiple in clock._pages(raw, events, params):
        if e["service"] not in {
            "checkoutservice",
            "emailservice",
            "shippingservice",
            "paymentservice",
            "cartservice",
            "frontend",
        }:
            continue
        if multiple or not 0 < e["visible_from"] <= turn:
            raise ValueError("check source and cut")
        call = e["call"]
        args = params[call]
        if e["service"] == "cartservice":
            cart.extend(s for _, s in rows if "EmptyCart" in s)
            continue
        page = []
        for n, line in rows:
            it = clock._event(line, args["pod_name"], e["service"])
            if not it:
                continue
            t, kind = it
            row = holmes_io.parse_object(line)
            msg = row["message"]
            if e["service"] == "emailservice" and re.fullmatch(
                r"A request to send order confirmation email to \S+ has been received\.",
                msg,
            ):
                kind = "received"
            if e["service"] == "frontend":
                if (
                    row.get("http.req.path") != "/cart/checkout"
                    or row.get("http.req.method") != "POST"
                ):
                    continue
                msg = (row.get("session"), row.get("http.req.id"))
            if kind in {"ship_start", "ship_end", "received", "sent"} and set(row) - {
                "timestamp",
                "severity",
                "name",
                "taskName",
                "message",
            }:
                raise ValueError("review additional fields")
            page.append((n, Marker(t, kind, e["visible_from"], msg)))
        if not page:
            continue
        allowed = clock.visible_times(args, footer, (item.ns for _, item in page))
        for n, item in page:
            if allowed and item.ns in allowed:
                hits[call, n] = item
    if not cart or not all(
        re.fullmatch(r"EmptyCartAsync called with userId=\S+\s*", s) for s in cart
    ):
        raise ValueError("check cart timer or source")
    return hits, len(cart)


def choose(hits, c, n, kind):
    item = hits[c, n]
    if item.kind != kind:
        raise ValueError("marker type changed")
    return item


def matches(windows, charges, shipping, mail, *, currency):
    """Two calls per phase. Printed timestamps and uniform phase order are assumptions."""
    if any(len(phase) != 2 for phase in (windows, charges, shipping, mail)):
        raise ValueError("only the observed two-order comparison")
    possible = []
    for pay in permutations(charges):
        for ship in permutations(shipping):
            for emails in permutations(mail):
                if all(
                    start <= p <= s0 <= s1 <= m0 <= m1 <= end
                    and (not currency or bill == code)
                    for (start, end, bill), (p, code), (s0, s1), (m0, m1) in zip(
                        windows, pay, ship, emails, strict=True
                    )
                ):
                    possible.append(
                        tuple(m[0] - s[1] for s, m in zip(ship, emails, strict=True))
                    )
    return sorted(possible)


def same_recipient(received, sent):
    to = re.fullmatch(
        r"A request to send order confirmation email to (\S+) has been received\.",
        received.message,
    )
    dest = re.fullmatch(r'order confirmation email sent to "([^"]+)"', sent.message)
    return bool(to and dest and to[1] == dest[1])


def overlap(hits):
    windows = []
    charges = []
    shipping = []
    mail = []
    for i in range(2):
        left = choose(hits, 6, 37 + 7 * i, "placing")
        right = choose(hits, 6, 49 + 5 * i, "placed")
        entry = choose(hits, 12, 56 + i, "place_order")
        msg = re.fullmatch(
            r'\[PlaceOrder\] user_id="([^"]+)" user_currency="([A-Z]{3})"',
            entry.message,
        )
        if (
            not msg
            or left.message != right.message
            or not all(left.message)
            or msg[1] != left.message[0]
            or not left.ns <= entry.ns <= right.ns
        ):
            raise ValueError("request/session mismatched")
        windows.append((entry.ns, right.ns, msg[2]))
        pay = choose(hits, 20, 1 + 2 * i, "charge")
        body = holmes_io.parse_object(
            pay.message.removeprefix("PaymentService#Charge invoked with request ")
        )
        charges.append((pay.ns, body["amount"]["currency_code"]))
        shipping.append(
            (
                choose(hits, 22, 11 + 4 * i, "ship_start").ns,
                choose(hits, 22, 12 + 4 * i, "ship_end").ns,
            )
        )
        received = choose(hits, 13, 27 + i, "received")
        sent = choose(hits, 12, 60 + i, "sent")
        if not same_recipient(received, sent):
            raise ValueError("recipient mismatched")
        mail.append((received.ns, sent.ns))
    if any(
        x == y for x, y in zip(hits[6, 37].message, hits[6, 44].message, strict=True)
    ):
        raise ValueError("distinct windows required")
    return [
        matches(windows, charges, shipping, mail, currency=c) for c in (False, True)
    ]


HEADER = (
    "run",
    "prose_turns",
    "final_turn",
    "mentions",
    "cart_mentions",
    "reading",
    "focus",
    "from",
    "to",
    "visible",
    "cart_lines",
    "delta_ns",
    "old_pair_ns",
    "distance_ns",
    "choices",
    "with_currency",
)


def inspect(run, raw):
    hist = holmes_io.evidence_history(raw)
    text = log_source_claims.prose(hist)
    final = int(list(text)[-1])
    all_text = "\n".join(text.values())
    mentions = "".join(
        k for k, pat in TERMS.items() if re.search(pat, all_text, re.IGNORECASE)
    )
    count = len(re.findall(TERMS["C"], all_text, re.IGNORECASE))
    if any(
        re.search(TERMS["C"], v, re.IGNORECASE) and int(k) != final
        for k, v in text.items()
    ):
        raise ValueError("earlier reference")
    tag, focus, points = TARGETS.get(run, ("other", -1, ()))
    if focus >= 0 and "EmptyCart" not in text[str(final)][focus : focus + 45]:
        raise ValueError("quotation moved")
    base = (run, len(text), final, mentions, count, tag, focus)
    if not points:
        return base + ("",) * 9
    replies = "\n".join(
        m["content"] for m in hist if m["role"] == "tool" and m.get("content")
    )
    if any(
        s + "service:v0.10.3" not in replies
        for s in ("cart", "checkout", "shipping", "email")
    ):
        raise ValueError("image reference missing")
    hits, n_cart = read(raw, final)
    a, b = [choose(hits, *point) for point in points]
    where = [f"{call}.{line}.{kind}" for call, line, kind in points]
    pair = distance = choices = filtered = ""
    if tag == "other_mail":
        recv = choose(hits, 16, 11, "received")
        old = choose(hits, 14, 44, "sent")
        if not same_recipient(recv, old) or same_recipient(recv, b):
            raise ValueError("recipient comparison changed")
        pair = old.ns - recv.ns
        distance = b.ns - old.ns
    if run == "FL02-r1":
        before, after = overlap(hits)
        choices = "|".join(str(t[0]) for t in before)
        filtered = "|".join(str(t[0]) for t in after)
    return base + (
        *where,
        max(a.visible, b.visible),
        n_cart,
        b.ns - a.ns,
        pair,
        distance,
        choices,
        filtered,
    )


def emit():
    out = csv.writer(sys.stdout, lineterminator="\n")
    out.writerow(HEADER)
    out.writerows(sorted(inspect(k, r) for k, r in _records()))


if __name__ == "__main__":
    emit()
