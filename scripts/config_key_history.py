"""Audit literal configuration keys against earlier verified Holmes replies. Never run a saved expression."""

from __future__ import annotations

import json
import re
from collections import Counter
from pathlib import Path

from scripts import harness_session as h
from scripts import redecision as rd
from triage import holmes_io, query_review, trajectory

FILE = Path(__file__).resolve().parents[1] / "docs" / "CONFIG_KEY_HISTORY.json"
KEY = re.compile(r"(?<![a-zA-Z0-9_])[A-Z][A-Z0-9]*_[A-Z0-9_]*[A-Z0-9](?![a-zA-Z0-9_])")
ENV = re.compile(r"(?<![A-Za-z0-9_])env(?:From)?(?![A-Za-z0-9_])", re.IGNORECASE)
OUTSIDE = {"TCP_RTO_MIN", "ENABLE_INSPEKTOR_GADGET"}
NAMES = (
    "RELEASE_TAG",
    "PAYMENT_SERVICE_ADDR",
    "PRODUCT_CATALOG_SERVICE_ADDR",
    "EMAIL_SERVICE_ADDR",
    "SHIPPING_SERVICE_ADDR",
    "CART_SERVICE_ADDR",
    "EXTRA_LATENCY",
    "DISABLE_PROFILER",
    "FRONTEND_ADDR",
)
FILTERS = {
    ("FL04-r1", 13): {"RELEASE_TAG": "env"},
    ("FL05-r3", 12): {"RELEASE_TAG": "tag", "PAYMENT_SERVICE_ADDR": "pay"},
    ("FL06-r1", 26): {"RELEASE_TAG": "reltag"},
    ("FL06-r1", 30): {"RELEASE_TAG": "reltag"},
    ("FL06-r3", 7): {"RELEASE_TAG": "rev_tag"},
}


def require(ok):
    if not ok:
        raise ValueError("config evidence mismatch")


def assigned(key, obj):
    """Candidate property in the result, never in a query echo or command header."""
    if isinstance(obj, list):
        return any(assigned(key, v) for v in obj)
    if isinstance(obj, str):
        return obj.startswith(key + "=")
    if not isinstance(obj, dict):
        return False
    return (
        obj.get("name") == key
        and "value" in obj
        or obj.get("n", obj.get("k")) == key
        and "v" in obj
        or key in obj
        or any(assigned(key, v) for v in obj.values())
    )


def earliest(key, turn, verified):
    evidence = []
    for row, pair in verified:
        if pair is None or row["kind"] != "jq" or row["visible_from"] > turn:
            continue
        args, body = pair
        if args["kind"] not in ("deployments", "replicasets", "pods"):
            continue
        if assigned(key, body["results"]):
            require(row["category"] == "nonempty" and row["turn"] < turn)
            evidence.append([row["turn"], row["call"], args["kind"]])
    return sorted(evidence)


def lines(history, archive):
    lookup = {c["tool_call_id"]: i for i, c in enumerate(archive, 1)}
    require(len(lookup) == len(archive))
    turn = 0
    for m in history:
        if m["role"] != "assistant":
            continue
        turn += 1
        if m.get("content"):
            yield turn, 0, m["content"]
        for call in m.get("tool_calls") or []:
            args = call["function"]["arguments"]
            yield (
                turn,
                lookup[call["id"]],
                args if isinstance(args, str) else h.encode(args),
            )


def values(env, key):
    result = []
    for entry in env:
        if type(entry) is str:
            if entry.startswith(key + "="):
                result.append(entry.split("=", 1)[1])
            continue
        for name, value in (("name", "value"), ("k", "v"), ("n", "v")):
            if entry.get(name) == key:
                result.append(entry[value])
    return result


def check_reference(case, receipts):
    """Checks scoped to explicit, observed shapes. The first checkout pair is positional."""
    if not case.startswith(("FL05-", "FL09-")):
        return
    rep = int(case[-1])
    payment = case.startswith("FL05-")
    row, (args, body) = receipts[([14, 10, 12] if payment else [12, 10, 9])[rep - 1]]
    prefix, key = (
        ("checkoutservice-", "PAYMENT_SERVICE_ADDR")
        if payment
        else ("productcatalogservice-", "EXTRA_LATENCY")
    )
    require(row["kind"] == "jq" and args["kind"] == "replicasets")
    versions = sorted(
        [
            i
            for i in body["results"]
            if i.get("name", i.get("rs", "")).startswith(prefix)
        ],
        key=lambda i: i["created"],
    )
    require(len(versions) == 2 and versions[0]["created"] < versions[1]["created"])
    actual = []
    for obj in versions:
        if payment and rep == 1:
            require(".containers[0].env" in args["jq_expr"])
            actual.append(values(obj["env"], key))
        elif payment and rep == 3:
            require(
                obj["containers"] == ["server"]
                and 'select(.name=="server")' in args["jq_expr"]
                and key in args["jq_expr"]
            )
            actual.append(obj["pay"])
        else:
            (container,) = [
                c
                for c in obj["img" if payment else "containers"]
                if c.get("name", c.get("n")) == "server"
            ]
            actual.append(values(container["env"], key))
    require(
        actual
        == (
            [["paymentservice:50051"], ["emailservice:5000"]]
            if payment
            else [[], ["290ms"]]
        )
    )
    if case == "FL09-r2":
        for call, ident in [(9, "pod"), (10, "rs")]:
            objs = receipts[call][1][1]["results"]
            for service in ("loadgenerator", "uptime-checker", "catalog-crawler"):
                (subject,) = [o for o in objs if o[ident].startswith(service + "-")]
                (container,) = subject["containers"]
                require(
                    values(container["env"], "FRONTEND_ADDR")
                    == (["frontend:80"] if service == "loadgenerator" else [])
                )


def audit(case, raw):
    history = holmes_io.evidence_history(raw)
    verified = list(query_review._bound_queries(raw, trajectory.review(raw)))
    receipts = {r["call"]: (r, p) for r, p in verified}
    check_reference(case, receipts)
    candidates = []
    for turn, call, text in lines(history, raw["tool_calls"]):
        keys = set(KEY.findall(text))
        if not keys and not (call and ENV.search(text)):
            continue
        item = {"turn": turn, "call": call, "fields": []}
        candidates.append(item)
        if call:
            args = json.loads(text)
            if "exclude_filter" in args:
                require(keys <= {"ENV_PLATFORM"})
                item["kind"] = "log_filter"
                continue
            if "columns" in args:
                require(keys and all(k.startswith(("USED_", "HARD_")) for k in keys))
                item["kind"] = "column"
                continue
            row, pair = receipts[call]
            require(
                row["turn"] == turn and row["kind"] == "jq" and pair and pair[0] == args
            )
            result = pair[1]
            item.update(
                kind="lookup" if keys else "projection", objects=result["matches_found"]
            )
            if keys:
                mapping = FILTERS[(case, call)]
                require(keys == set(mapping))
                item["hits"] = {
                    str(NAMES.index(k)): sum(
                        bool(r.get(mapping[k])) for r in result["results"]
                    )
                    for k in sorted(keys)
                }
            if row["category"] == "empty":
                require(
                    case == "FL02-r1"
                    and call == 34
                    and result["total_items_processed"] == 0
                )
                require(
                    args["label_selector"]
                    == result["scope"]["label_selector"]
                    == "null"
                )
                follow, answer = receipts[35]
                require(
                    follow["turn"] == turn + 1
                    and answer[0]["label_selector"] is None
                    and answer[1]["scope"]["label_selector"] is None
                )
                require(
                    answer[0]["kind"] == args["kind"] == "pods"
                    and args["namespace"] == answer[0]["namespace"]
                )
                require(
                    ENV.search(answer[0]["jq_expr"])
                    and answer[0]["jq_expr"] != args["jq_expr"]
                )
                item["next"] = answer[1]["matches_found"]
        else:
            item["kind"] = "text"
            item["excluded"] = len(keys & OUTSIDE)
            keys -= OUTSIDE
        for key in sorted(keys):
            require(key in NAMES)
            prev = earliest(key, turn, verified)
            visible = any(
                key in h.encode(m.get("content"))
                for m in history[: prefix(history, turn)]
                if m["role"] != "assistant"
            )
            item["fields"].append(
                {"key": NAMES.index(key), "literal": visible, "sources": prev}
            )
    return candidates


def prefix(history, turn):
    return [i for i, m in enumerate(history) if m["role"] == "assistant"][turn - 1]


def generate():
    return {case: audit(case, raw) for case, raw in rd._records()}


def summarize(data):
    require([k + ".json" for k in data] == list(rd.trajectory_cost.FILES))
    c = Counter()
    for rows in data.values():
        turns = [r["turn"] for r in rows]
        require(turns == sorted(turns))
        tags = set()
        for r in rows:
            group = r["kind"]
            require(group in ("log_filter", "column", "projection", "lookup", "text"))
            require((group == "text") == (r["call"] == 0))
            c[group] += 1
            if group in ("projection", "lookup"):
                c["empty"] += r["objects"] == 0
                if r["objects"] == 0:
                    require(r["next"] == 15)
            if group == "lookup":
                require(set(r["hits"]) == {str(f["key"]) for f in r["fields"]})
                c["no_hit"] += sum(x == 0 for x in r["hits"].values())
                require(all(0 <= n <= r["objects"] for n in r["hits"].values()))
            for field in r["fields"]:
                c[group + "_keys"] += 1
                require(field["key"] in range(len(NAMES)))
                prior = field["sources"]
                require(
                    all(
                        0 < t < r["turn"]
                        and q > 0
                        and kind in ("pods", "replicasets", "deployments")
                        for t, q, kind in prior
                    )
                )
                c[group + "_no_prior"] += not prior
                c["not_literal"] += not field["literal"]
                tags.add(field["key"])
        c["per_run_keys"] += len(tags)
        c["with_field"] += bool(tags)
    return dict(c)


if __name__ == "__main__":
    print(h.encode(summarize(h.get(FILE))))
