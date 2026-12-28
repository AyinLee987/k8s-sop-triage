"""Post-hoc comparison against a pre-existing local draft warning. Read only."""

from scripts.fl_slice_eval import compare, tally
from scripts.fl_slice_trial import prepare
from scripts.redecision import _records
from triage import endpoint_query, endpoint_repair, trajectory


def alias_warning(expr, version):
    if version != "discovery.k8s.io/v1":
        return None
    try:
        shape = endpoint_query._projection(expr, include_lengths=True)
    except (ValueError, RecursionError):
        return None
    return shape.ready_addresses or (
        shape.address_index == "direct"
        and endpoint_query._IP.fullmatch(shape.fields.get("ready", "")) is not None
    )


def previews():
    out = {}
    for name, raw in _records():
        trace = trajectory.review(raw)
        view = endpoint_repair.inspect(raw, trace)
        if view:
            for row in view["proposals"]:
                key = name, row["call"]
                if key in out:
                    raise ValueError("duplicate preview")
                out[key] = row
    return out


def extend(mask, flag):
    return mask + "R" if flag and "R" not in mask else mask


def supplement(root):
    packets, key, plan = prepare(root, audit=True)
    drafts = previews()
    result = []
    for p, (case, issued, saved, asked, v, _), ref, existing in zip(
        packets, key, plan["labels"], plan["controls"], strict=True
    ):
        row = drafts.pop((case, saved), {})
        if row and (row["turn"] != asked or row["visible_from"] != v):
            raise ValueError("mismatched preview")
        ready = row.get("action") == "clarify_ready" or (
            row.get("action") in ("reuse", "draft") and row.get("review_ready") is True
        )
        version = get_version(p)
        built_in = extend(existing["combined"], ready)
        checked = alias_warning(p["query"]["jq_expr"], version)
        warning = extend(built_in, checked is True)
        for arm, mask in (("preview", built_in), ("early", warning)):
            result.append(
                {
                    "run": case,
                    "issued": issued,
                    "archive": saved,
                    "asked": asked,
                    "visible": v,
                    "arm": arm,
                    "rep": 0,
                    "parser_abstained": checked is None,
                    **compare(ref, (mask, existing["observed"], existing["same_page"])),
                }
            )
    if drafts:
        raise ValueError("unexpected draft coverage")
    return result, {
        a: tally([r for r in result if r["arm"] == a]) for a in ("preview", "early")
    }


def get_version(p):
    import json

    return json.loads(p["response"])["scope"]["api_version"]
