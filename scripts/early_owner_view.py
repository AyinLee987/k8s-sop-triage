"""Rebuild a standalone R374 comparison without any original cluster identifiers."""

import argparse
from pathlib import Path

from scripts import early_owner_result as result

h, need, t = result.h, result.need, result.t
DOC = result.DOC.with_name("EARLY_OWNER.html")
TEMPLATE = Path(__file__).with_name("early_owner_view.html")


def records():
    result.verified()
    first, reviews, _ = result.align(h.get(result.DOC))
    expected = t.archive.references()
    observations = (
        t.archive.older.load_inputs()["observations"]
        | t.archive.newer.source.verified()["cases"]
    )
    cases = []
    plan = t.verified()
    for (scene, i), initial in sorted(first.items()):
        truth = expected[scene]["expected"]
        route = expected[scene]["afterwards"]
        service, kind = route
        source = observations[scene]
        base = source["connections"]["healthy"][service]
        now = source["connections"]["incident"][service]
        values = [
            v
            for v in source["probe"]["rows"]
            if v["service"] == service and v["mode"] == "grpc"
        ]
        need(len(values) == 1)
        probe = values[0]
        cases.append(
            {
                "scene": scene,
                "rep": i,
                "cut": plan["meta"][scene]["cut"],
                "target": service,
                "fast": now["fast"],
                "slow": now["slow"],
                "unknown": now["unknown"],
                "baselineFast": base["fast"],
                "probeSlow": probe["slow"],
                "probeSuccess": probe["success"],
                "truth": truth,
                "route": kind,
                "initial": initial,
                **{arm: reviews.get((scene, i, arm)) for arm in ("A", "B")},
                **{
                    arm: result.simple(initial, route, arm)
                    if initial is not None
                    else None
                    for arm in ("switch", "hold")
                },
            }
        )
    return cases


def build():
    source = TEMPLATE.read_text(encoding="utf8")
    need(source.count("<!--DATA-->") == 1)
    encoded = h.encode(records()).replace("<", r"\u003c")
    return source.replace("<!--DATA-->", encoded)


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--check", action="store_true")
    args = parser.parse_args()
    page = build()
    if args.check:
        need(DOC.read_text(encoding="utf8") == page)
    else:
        DOC.write_text(page, encoding="utf8", newline="\n")
    print("OK")
