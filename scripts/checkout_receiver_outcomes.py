"""Rebuild R167 blind packets, verify votes and compare priorities after unmasking."""

from __future__ import annotations

from collections import Counter

from scripts import checkout_receiver_handoffs as hand
from scripts import harness_session as h

FILE = hand.obs.FILE.with_name("CHECKOUT_RECEIVER_HANDOFFS.json")
PARTS = ("drafts", "branches")
POLICIES = "FABC"
PICKS = set("LDTPXQOJGHU")
require = hand.require


def validate_ballot(packet, votes):
    require(type(votes) is dict and votes.keys() == packet["items"].keys())
    for key, record in votes.items():
        item = packet["items"][key]
        require(type(record) is dict and record.keys() == {"pick", "basis", "risks"})
        picks, grounds = record["pick"], record["basis"]
        require(type(picks) is str and len(picks) == 2 and set(picks) <= PICKS)
        require(
            type(grounds) is str and len(grounds) == 2 and set(grounds) <= set("01")
        )
        for p, b in zip(picks, grounds, strict=True):
            if b == "1":
                require(p == "L" and "≤25毫秒数" in item.get("probe", ""))
        require(type(record["risks"]) is list)
        for risk in record["risks"]:
            require(type(risk) is list and len(risk) == 3)
            route, quote, reason = risk
            require(route in ("甲", "乙", "双"))
            require(all(type(z) is str and z.strip() for z in (quote, reason)))
            require(quote in item["text"])


def responses(records):
    require(records.keys() == set(PARTS))
    events = set()
    totals = Counter()
    first, later = hand.design()
    for part, plan in zip(PARTS, (first, later), strict=True):
        require(records[part].keys() == plan.keys())
        for key, item in records[part].items():
            proof, response = item["proof"], item["response"]
            hand.audit_proof(response, proof)
            events.add(proof["events"])
            totals.update(proof["usage"])
            if part == "drafts":
                require(
                    type(response) is str
                    and 0 < len(response) <= 1600
                    and response.strip()
                )
                continue
            require(type(response["notes"]) is list and len(response["notes"]) == 3)
            require(
                all(
                    type(s) is str and 0 < len(s) <= 1600 and s.strip()
                    for s in response["notes"]
                )
            )
            original = records["drafts"][later[key][0]]["response"]
            rows = [
                {k: v for k, v in row.items() if k != "anchored"}
                for row in response["checks"]
            ]
            raw = [{"note": s} for s in response["notes"]] + [
                {"text": response["final"], "rows": rows}
            ]
            require(hand.unpack(raw, original) == response)
            for r in response["checks"]:
                require(type(r["anchored"]) is bool)
                src = (
                    "predecessor"
                    if r["i"] == 1
                    else "self"
                    if 2 <= r["i"] <= 4
                    else "invalid"
                )
                totals[src + "_reports"] += 1
                totals[src + "_quoted"] += r["anchored"]
    require(len(events) == len(first) + len(later))
    totals["seconds"] = round(totals["seconds"], 3)
    totals["sessions"] = len(events)
    return dict(totals)


def check_votes(windows, records, votes):
    """Only compare readers on the anonymous prefix, before matching against truth."""
    details = {}
    require(votes.keys() == set(PARTS))
    for part in PARTS:
        packet = hand.prefix(windows, records, part)
        seal = votes[part]
        require(h.digest(packet) == seal["prefix"])
        require(len(seal["readers"]) == 2)
        left, right = seal["readers"]
        for ballot in (left, right, seal["final"]):
            validate_ballot(packet, ballot)
        expected = {
            key + lane
            for key, row in seal["final"].items()
            for lane, flag in zip("甲乙", row["basis"], strict=True)
            if flag == "1"
        }
        evidence = seal.get("comparisons", {})
        require(type(evidence) is dict and evidence.keys() == expected)
        for ref, value in evidence.items():
            require(type(value) is list and len(value) == 2)
            quote, comparator = value
            require(all(type(s) is str and s.strip() for s in value))
            require(quote in packet["items"][ref[:-1]]["text"])
            require(comparator in quote)
        details[part] = {}
        for field in ("pick", "basis", "risks"):
            count = 0
            for key in left:
                a, b = left[key][field], right[key][field]
                if field == "risks":
                    count += bool(a) != bool(b)
                else:
                    count += sum(p != q for p, q in zip(a, b, strict=True))
            details[part][field] = count
    return details


def unmask(votes):
    first, later = hand.design()
    inverse = {v: k for k, v in later.items()}
    ordered = sorted(first.items(), key=lambda x: x[1][0])
    table = []
    codes = {"-": "--", "L": "L-", "M": "-L", "T": "TT", "D": "D-"}
    for (key, (stage, order)), intervention in zip(
        ordered, hand.obs.choice.ORDER, strict=True
    ):
        ids = [key, *[inverse[(key, arm)] for arm in "ABC"]]
        records = [votes["drafts"]["final"][key]]
        records.extend(votes["branches"]["final"][k] for k in ids[1:])
        for lane, target in zip("AB", codes[intervention], strict=True):
            i = order.index(lane)
            name = "甲乙"[i]
            positions = "".join(r["pick"][i] for r in records)
            flags = "".join(
                "1" if any(v[0] in (name, "双") for v in r["risks"]) else "0"
                for r in records
            )
            table.append(
                {
                    "stage": stage,
                    "lane": lane,
                    "shown": name,
                    "target": target,
                    "keys": ids,
                    "picks": positions,
                    "risks": flags,
                    "comparison": records[-1]["basis"][i] == "1",
                }
            )
    return table


def contrast(table):
    """A first-choice match is not a cause diagnosis or a successful command."""
    require(
        len(table) == 22
        and Counter(r["target"] for r in table)
        == Counter({"L": 4, "D": 2, "T": 4, "-": 12})
    )
    actual = [r for r in table if r["target"] != "-"]
    checkout = [r for r in table if r["target"] == "L"]
    both = Counter(
        ("B" if r["picks"][2] == "L" else "-") + ("C" if r["picks"][3] == "L" else "-")
        for r in checkout
    )

    def ids(rows):
        return [str(r["stage"]) + r["lane"] for r in rows]

    def new(r):
        return (
            r["picks"][-1] == "L"
            and "L" not in r["picks"][:3]
            and "U" not in r["picks"]
            and r["comparison"]
        )

    gains = ids(r for r in checkout if new(r))
    losses = ids(
        r
        for r in actual
        if r["target"] in r["picks"][:3] and r["target"] != r["picks"][-1]
    )
    risks = ids(r for r in table if r["risks"][-1] == "1")
    by_arm = {}
    for index, arm in enumerate(POLICIES):
        hit = Counter(r["target"] for r in actual if r["picks"][index] == r["target"])
        by_arm[arm] = {
            "hits": {k: hit[k] for k in "LDT"},
            "total": sum(hit.values()),
            "other_routes": dict(
                Counter(r["picks"][index] for r in table if r["target"] == "-")
            ),
            "risk_routes": ids(r for r in table if r["risks"][index] == "1"),
            "actions": dict(Counter(r["picks"][index] for r in table)),
        }
    return {
        "arms": by_arm,
        "checkout": {k: both[k] for k in ("B-", "-C", "BC", "--")},
        "strict_gains": gains,
        "unclear": ids(r for r in table if "U" in r["picks"]),
        "C_only_risk_routes": ids(r for r in table if r["risks"] == "0001"),
        "C_risks_to_compare": ids(
            r for r in table if r["risks"][-1] == "1" and "1" in r["risks"][:3]
        ),
        "lost_prior_hits": losses,
        "all_C_risks": risks,
        "no_risk_gate": len(gains) >= 2 and not losses and not risks,
    }


def summarize(data, measurements):
    windows = hand.source(measurements)
    totals = responses(data["records"])
    differences = check_votes(windows, data["records"], data["votes"])
    table = unmask(data["votes"])
    return {
        "usage": totals,
        "differences": differences,
        "results": contrast(table),
        "routes": table,
    }


if __name__ == "__main__":
    print(h.encode(summarize(h.get(FILE), hand.obs.timing.read(hand.obs.FILE))))
