"""Read a second bucket on the same kubelet page, keeping the legacy reader intact."""

from __future__ import annotations

from decimal import Decimal

from experiments.business import checkout_probe_pair as replica
from scripts import catalog_live_probe as original
from scripts import liveness_projection as projection
from scripts.liveness_windows import delta, natural

WATCH = "ABTPXQLM"
TARGETS = "ATLM"


def require(ok):
    if not ok:
        raise ValueError("inconsistent checkout receiver observation")


def destination(ns, pod, all_pods, uid, side):
    require(side in set(TARGETS))
    # Use the same closed inventory, full address uniqueness and template checks
    # as in R151, with two additional, explicitly scoped callers in this study.
    return replica._verify_pod(ns, pod, tuple(all_pods), uid, side)


def read(page, *, pod, container, uid, namespace):
    sample = original.read(
        page, pod=pod, container=container, uid=uid, namespace=namespace
    )
    target = {
        "namespace": namespace,
        "pod": pod,
        "container": container,
        "probe_type": "Liveness",
    }
    found = []
    for line in page.splitlines():
        if line.split("{", 1)[0] != projection.PREFIX + "bucket":
            continue
        _, labels, value = projection.parse(line)
        bound = labels.pop("le")
        if labels == target and Decimal(bound) == Decimal("0.025"):
            require(
                bound == "0.025" and value == int(value) and 0 <= value <= sample["le"]
            )
            found.append(int(value))
    require(len(found) == 1)
    result = {**sample, "le25": found[0]}
    validate(result)
    return result


def plain(sample):
    return {k: v for k, v in sample.items() if k != "le25"}


def validate(sample):
    if "epoch" in sample:
        original._check(plain(sample))
    lo = sample["le25"]
    require(natural(lo) and lo <= sample["le"] <= sample["count"])
    floor = (sample["le"] - lo) * 0.025 + (sample["count"] - sample["le"]) * 0.1
    require(sample["total"] + 1e-8 >= floor)
    if sample["count"] == sample["le"]:
        ceiling = lo * 0.025 + (sample["le"] - lo) * 0.1
        require(sample["total"] <= ceiling + 1e-8)


def compare(start, end, *, previous=None):
    for sample in (start, end, previous):
        if sample is not None:
            validate(sample)
    result = original.compare(
        plain(start), plain(end), previous=None if previous is None else plain(previous)
    )
    require(result["valid"])
    if previous is not None:
        validate(
            {
                **original._interval(plain(previous), plain(start)),
                "le25": delta(previous["le25"], start["le25"]),
            }
        )
    result.update(le25=delta(start["le25"], end["le25"]))
    validate(result)
    return result
