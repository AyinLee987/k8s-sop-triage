"""Replay the nine anonymous R142 windows offline.

Identity checks here bind the published aliases. The operator verifies the
original node, process, container and Pod identities and client coverage.
"""

from __future__ import annotations

import json
from pathlib import Path

from experiments.business import catalog_live_client as client
from scripts.catalog_live_probe import compare

SOURCE = Path(__file__).resolve().parents[1] / "docs" / "CATALOG_LIVE.json"
DELAYS = (None, "A", None, "B", None, "B", None, "A", None)
UNDECIDED = "undetermined"


def _page(page):
    if (
        type(page) is not dict
        or page.keys() != {"at", "took", "values"}
        or type(page["values"]) is not dict
        or page["values"].keys() != {"A", "B"}
    ):
        raise ValueError("expected two targets on one scrape")
    at, took = page["at"], page["took"]
    if (
        any(type(t) not in (int, float) or not 0 <= t < 2**53 for t in (at, took))
        or not at < at + took
    ):
        raise ValueError("invalid scrape clock")
    for side, sample in page["values"].items():
        if type(sample) is not dict:
            raise ValueError("missing reading")
        if sample.keys() == {"invalid"} and type(sample["invalid"]) is str:
            continue
        expected = {
            "namespace": "copy",
            "pod": f"catalog-{side.lower()}",
            "container": "server",
            "uid": side,
            "epoch": "1",
        }
        if "invalid" in sample or not expected.items() <= sample.items():
            raise ValueError("unexpected anonymous identity")
    return at + took


def _business(slow):
    if slow * 5 >= 4 * client.COUNT:
        return "slow"
    if slow * 5 <= client.COUNT:
        return "fast"
    return UNDECIDED


def _client_span(rows):
    # Connections overlap, then warmups overlap. Both precede one fixed schedule.
    ready = max(ns for _, seq, ns, _, _ in rows if seq == -1)
    warmup = max(ns for _, seq, ns, _, _ in rows if seq == 0)
    end = max(
        (seq - 1) * client.PERIOD_NS + late + ns
        for _, seq, ns, late, _ in rows
        if seq > 0
    )
    return (ready + warmup + end) / 1e9


def replay(data: list) -> list[dict]:
    """Reject malformed exports. Retain unscorable windows and their observations."""
    if type(data) is not list or len(data) != len(DELAYS):
        raise ValueError("expected all nine windows")
    results = []
    previous = None
    previous_done = 0.0
    for stage, delay in enumerate(DELAYS, 1):
        item = data[stage - 1]
        if (
            type(item) is not dict
            or item.keys() != {"stage", "delay", "before", "after", "completed", "rows"}
            or type(item["stage"]) is not int
            or item["stage"] != stage
            or item["delay"] != delay
            or type(item["completed"]) is not bool
            or type(item["rows"]) is not list
            or any(type(row) is not list for row in item["rows"])
        ):
            raise ValueError("unexpected trial schema or schedule")
        start, end = item["before"], item["after"]
        start_done, end_done = _page(start), _page(end)
        if (
            (stage == 1 and start["at"] != 0)
            or (stage > 1 and start["at"] < previous_done + 20)
            or end["at"] <= start_done
        ):
            raise ValueError("overlapping scrapes or missing settling time")
        rows = item["rows"]
        traffic = client.parse("\n".join(json.dumps(r, allow_nan=False) for r in rows))
        covered = item["completed"] and traffic["valid"]
        # Compare elapsed spans only. The host and client have different origins.
        if covered and _client_span(rows) > end["at"] - start_done:
            raise ValueError("client measurements cannot fit between scrapes")
        probes = {
            side: compare(
                start["values"][side],
                end["values"][side],
                previous=previous[side] if previous is not None else None,
            )
            for side in "AB"
        }
        valid = covered and all(p["valid"] for p in probes.values())
        result = {"stage": stage, "delay": delay, "valid": valid, "match": valid}
        for side in "AB":
            c, p = traffic[side], probes[side]
            business = _business(c["slow"]) if valid else UNDECIDED
            probe = p["decision"] if valid else UNDECIDED
            expected_probe = "slow" if side == delay else "fast"
            expected_business = "slow" if side == "B" else expected_probe
            result["match"] &= probe == expected_probe and business == expected_business
            result[side] = {
                "business": business,
                "median_ms": c["median_ms"],
                "requests_slow": c["slow"],
                "attempts": c["attempts"],
                "client_valid": c["valid"],
                "probe": probe,
                "n": p["count"],
                "slow": p["slow"],
                "success": p["success"],
                "failed": p["failed"],
                "unknown": p["unknown"],
                "probe_reason": p["reason"],
            }
        results.append(result)
        previous, previous_done = end["values"], end_done
    return results


def main():
    results = replay(json.loads(SOURCE.read_text(encoding="utf-8")))
    columns = ("stage", "delay", "valid", "match", "side", *results[0]["A"])
    print(*columns, sep="\t")
    for result in results:
        for side in "AB":
            row = {**result, "side": side, **result[side]}
            print(*(row[key] for key in columns), sep="\t")


if __name__ == "__main__":
    main()
