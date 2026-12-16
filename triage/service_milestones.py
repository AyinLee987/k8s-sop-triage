"""Review selector and ready-member observations in their original visibility order.

These are opportunities to review a hypothesis. They cannot establish the
recipient of a specific request or when a correct diagnosis was possible.
"""

from __future__ import annotations

from triage import endpoint_overlap, service_projection, service_targets


def _observations(services, slices):
    by_turn = {}
    expected = 0
    for event, items in services:
        for name, item in items.items():
            point = {
                "kind": "service",
                "call": event["call"],
                "service": name,
                "app": item["selected_app"],
                "changed": item["changed"],
                "ports": item["ports"],
                "supplemental": bool(event.get("supplemental")),
            }
            by_turn.setdefault(event["visible_from"], []).append(point)
    for event, pair in slices:
        if not pair:
            continue
        visible = event["visible_from"]
        # Require both a directly named Service and a complete same-page member witness.
        if service_targets.assess(*pair, [], visible)["state"] != "checked":
            continue
        view = endpoint_overlap.summarize(*pair)
        for match in view["pairs"] if view else ():
            if match["expected_same_app"]:
                expected += 1
                continue
            point = {
                "kind": "shared",
                "call": event["call"],
                "services": match["services"],
                "shared_targets": match["shared_targets"],
                "with_equal_slice_port": match["with_equal_slice_port"],
            }
            by_turn.setdefault(visible, []).append(point)
    return by_turn, expected


def _aligned(seen, shared):
    """Match an observed deviation to the peer's *expected* app, with observation status separate."""
    for pair in sorted(shared):
        a, b = pair
        for name, peer in ((a, b), (b, a)):
            app = service_projection.expected_app(peer)
            apps = seen.get(name, {})
            if set(apps) != {app}:
                continue
            other = seen.get(peer, {})
            status = "not_observed"
            if other:
                status = "conflict" if len(other) > 1 else "same_app" if app in other else "other_app"
            yield {
                "service": name,
                "peer": peer,
                "app": app,
                "peer_selector": status,
                "service_calls": sorted(apps[app]),
                "slice_calls": sorted(shared[pair]),
                "peer_calls": sorted(n for calls in other.values() for n in calls),
            }


def inspect(raw):
    """Fold each turn atomically. Preserve first observations, including all tied calls."""
    services, slices, turns = service_targets._linked(raw, review_fields=True)
    groups, expected = _observations(services, slices)
    seen, shared, first, observations = {}, {}, {}, []
    for visible, events in sorted(groups.items()):
        events.sort(key=lambda x: (x["call"], x.get("service", ""), x.get("services", [])))
        for event in events:
            call = event["call"]
            if event["kind"] == "service":
                apps = seen.setdefault(event["service"], {})
                apps.setdefault(event["app"], []).append(call)
            else:
                shared.setdefault(tuple(event["services"]), []).append(call)

        changes = [e for e in events if e.get("changed")]
        overlaps = [e for e in events if e["kind"] == "shared"]
        linked = list(_aligned(seen, shared))
        for key, items in (("selector", changes), ("shared", overlaps), ("aligned", linked)):
            if items and key not in first:
                first[key] = {"visible_from": visible, "items": items}
        observations.append(
            {
                "visible_from": visible,
                "events": events,
                "aligned": linked,
                "conflicts": sorted(name for name, apps in seen.items() if len(apps) > 1),
            }
        )
    return {
        "turns": turns,
        "expected_shared_pairs": expected,
        "first": first,
        "observations": observations,
    }
