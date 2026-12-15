"""Independent reconciliation of synthetic, single-SKU USD orders. No model or network access."""

from __future__ import annotations

from dataclasses import dataclass

CHECKS = (
    "order_terms",
    "cart_quote",
    "receipt_quote",
    "page_pair",
    "charge_quote",
    "charge_order",
    "receipt_order",
)
STATES = ("match", "mismatch", "unknown")
MAX_CENTS = 2**63 - 1


def _integer(value, low, high):
    return value if type(value) is int and low <= value <= high else None


def cents(value) -> int | None:
    """Accept integer cents or an exact USD protobuf Money projection. Never round sub-cent input."""
    if not isinstance(value, dict):
        return _integer(value, 0, MAX_CENTS)
    units = _integer(value.get("units"), 0, MAX_CENTS // 100)
    nanos = _integer(value.get("nanos"), 0, 999_999_999)
    if value.get("currency") != "USD" or units is None or nanos is None or nanos % 10_000_000:
        return None
    return _integer(units * 100 + nanos // 10_000_000, 0, MAX_CENTS)


def _total(terms):
    unit, qty, fee = terms
    if None in terms:
        return None
    return _integer(unit * qty + fee, 0, MAX_CENTS)


def _compare(a, b):
    if a is None or b is None:
        return "unknown"
    return "match" if a == b else "mismatch"


@dataclass(frozen=True)
class Observation:
    quote: tuple
    order: tuple
    cart: int | None
    receipt: int | None
    charge: int | None

    @classmethod
    def from_row(cls, row):
        usd = row.get("currency", "USD") == "USD"

        def amount(name):
            return cents(row.get(name)) if usd else None

        q = _integer(row.get("quantity"), 1, 10)
        # The v1 capture has already checked the order quantity and one Charge RPC.
        # If a less complete source supplies explicit overrides, honor them.
        order_q = _integer(row.get("order_quantity", q), 1, 10)
        single = _integer(row.get("charge_count", 1), 1, 1)
        return cls(
            (amount("unit"), q, amount("shipping")),
            (amount("order_unit"), order_q, amount("order_shipping")),
            amount("cart"),
            amount("receipt"),
            amount("charge") if single else None,
        )

    def reconcile(self):
        expected, ordered = _total(self.quote), _total(self.order)
        terms = [_compare(q, o) for q, o in zip(self.quote, self.order)]
        # A wrong unit price and an offsetting freight error can have an unchanged total.
        components = "mismatch" if "mismatch" in terms else _compare(expected, ordered)
        return {
            "order_terms": components,
            "cart_quote": _compare(self.cart, expected),
            "receipt_quote": _compare(self.receipt, expected),
            "page_pair": _compare(self.cart, self.receipt),
            "charge_quote": _compare(self.charge, expected),
            "charge_order": _compare(self.charge, ordered),
            "receipt_order": _compare(self.receipt, ordered),
        }


class Reconciler:
    """One finite batch, keyed by capture scope and order number, never by price or contents."""

    def __init__(self):
        self._orders = {}
        self.duplicates = self.rejected = 0

    def observe(self, scope: str, row: dict):
        if (
            not isinstance(scope, str)
            or not scope
            or not isinstance(row, dict)
            or _integer(row.get("order"), 1, 2**31 - 1) is None
        ):
            self.rejected += 1
            return
        key = (scope, row["order"])
        obs = Observation.from_row(row)
        sku = row.get("sku")
        current = (sku if isinstance(sku, str) else None, obs)
        # Keep unique normalized variants so even duplicate counts are independent of arrival order.
        variants = self._orders.setdefault(key, set())
        self.duplicates += int(current in variants)
        variants.add(current)

    def summary(self, *, source_errors: int = 0):
        checks = {name: dict.fromkeys(STATES, 0) for name in CHECKS}
        matrix = {page: dict.fromkeys(STATES, 0) for page in STATES}
        conflicts = incomplete = violations = 0
        for variants in self._orders.values():
            if len(variants) != 1:
                conflicts += 1
                result = dict.fromkeys(CHECKS, "unknown")
            else:
                result = next(iter(variants))[1].reconcile()
            incomplete += int("unknown" in result.values())
            violations += int("mismatch" in result.values())
            for name, state in result.items():
                checks[name][state] += 1
            matrix[result["page_pair"]][result["charge_quote"]] += 1
        complete = bool(self._orders) and not (incomplete or self.rejected or source_errors)
        return {
            "orders": len(self._orders),
            "duplicates": self.duplicates,
            "conflicts": conflicts,
            "rejected": self.rejected,
            "source_errors": source_errors,
            "incomplete": incomplete,
            "violations": violations,
            "complete": complete,
            "verdict": "violation" if violations else ("ok" if complete else "unknown"),
            "checks": checks,
            "pages_by_charge": matrix,
        }


def render(summary: dict) -> str:
    """Prometheus text format for a single replay snapshot. Enumerate only constant metric names/labels."""
    prefix = "boutique_amount_lab_"
    lines = []
    descriptions = {
        "orders": "Distinct orders in the replay batch.",
        "duplicates": "Repeated copies of an identical order observation.",
        "conflicts": "Orders quarantined because observations disagree.",
        "rejected": "Rows without a usable order key.",
        "source_errors": "Replay batch and input validation errors.",
        "incomplete": "Orders with at least one unknown check.",
        "violations": "Orders with at least one confirmed mismatch.",
        "complete": "One if all expected observations are available, zero otherwise.",
    }
    for name, help_text in descriptions.items():
        lines.append(f"# HELP {prefix}{name} {help_text}")
        lines.append(f"# TYPE {prefix}{name} gauge")
        lines.append(f"{prefix}{name} {int(summary[name])}")
    lines.append(f"# HELP {prefix}checks Orders by reconciliation check and outcome.")
    lines.append(f"# TYPE {prefix}checks gauge")
    for check in CHECKS:
        for state in STATES:
            count = int(summary["checks"][check][state])
            lines.append(f'{prefix}checks{{check="{check}",state="{state}"}} {count}')
    lines.append(f"# HELP {prefix}pages_by_charge Orders by page agreement and simulated charge agreement with quote.")
    lines.append(f"# TYPE {prefix}pages_by_charge gauge")
    for pages in STATES:
        for charge in STATES:
            count = int(summary["pages_by_charge"][pages][charge])
            lines.append(f'{prefix}pages_by_charge{{pages="{pages}",charge="{charge}"}} {count}')
    return "\n".join(lines) + "\n"
