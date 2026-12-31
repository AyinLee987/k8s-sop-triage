"""Offline R347/R348 comparison. Build only from verified, published projections."""

import argparse
import json
import re
from pathlib import Path

from scripts import column_audit as audit
from scripts import column_sessions as setup
from scripts import priority_trace_view as trace
from scripts import quota_signal

h, need = setup.h, setup.need
TEMPLATE = Path(__file__).with_suffix(".html")
PAGE = setup.DOC.with_name("COLUMN_TRACE.html")
TAG = "<!--COLUMN_DATA-->"
INDEX = "82a7630b0a9b21423562378f7ad8693ee187957e8c500e7818e5102d05977328"


def request_index(text):
    """Do not load original model sessions to build the request links."""
    need(text.count("const rows=") == 1)
    public, _ = json.JSONDecoder().raw_decode(text.split("const rows=")[1])
    need(h.digest([[x["case"], x["batches"]] for x in public]) == INDEX)
    meta = setup.intake.verified()["pages"]
    results = {}
    for record in public:
        k = record["case"]
        need(k not in results and re.fullmatch(r"F[LV][0-9]{2}-r[123]", k))
        groups = record["batches"]
        need(not groups[-1] and len(groups) - 1 == meta[k]["stop"])
        ids = [r[0] for batch in groups for r in batch]
        need(ids == list(range(1, len(ids) + 1)) and meta[k]["cut"] == 8)
        items = {}
        for t, batch in enumerate(groups[:8], 1):
            for i, tool, service, state in batch:
                if i not in meta[k]["early"]["usable"]:
                    continue
                need(
                    tool in trace.TOOLS.values()
                    and state in ("data", "returned", "unknown")
                )
                need(service is None or service in setup.inp.NAMES)
                items[str(i)] = [t, tool, service]
        need(set(map(int, items)) == set(meta[k]["early"]["usable"]))
        results[k] = items
    need(len(results) == 42 and results.keys() == meta.keys())
    return results


def status(rs, flags, obs):
    """A version object must be wholly present for the conservative check."""
    states = {}
    for col, arm in enumerate(setup.ARMS):
        shown = [
            [row[0], row[1], token[col], row[3]]
            for row, token in zip(rs, flags, strict=True)
            if token[col]
        ]
        state, match = quota_signal.merge(shown)
        need(obs["drop"][arm] == bool(match) and not obs["mismatch"][arm])
        if match:
            code = "matched" if obs["paired"][arm] else obs["reason"][arm]
            states[arm] = [code, *match["limits"], match["method"]]
        elif not shown:
            states[arm] = ["cut" if rs else "absent"]
        else:
            states[arm] = [state]
    return states


def pack(doc, record, pages, layer, index, config):
    cut = record["cut"]
    need(cut == pages["cut"] == 8)
    source = {p["issued"]: p for p in pages["pages"] if p["turn"] <= cut}
    versions = {
        p["issued"]: p for p in record["pages"] if str(p["issued"]) in config["tools"]
    }
    need(set(source) | set(versions) == set(map(int, config["tools"])))
    data = {s: {"rs": [], "metrics": []} for s in setup.inp.NAMES}
    linked = {}
    for kind in ("rs", "readings"):
        for row, flags in zip(doc[kind], record[kind], strict=True):
            (i, t, next_turn), service = row[:2]
            if t > cut:
                continue
            need(next_turn == t + 1 and index[str(i)][0] == t)
            tool = index[str(i)][1]
            a, b, c, d, _, a_plus, b_plus = flags
            need((a is None) == (b is None) and (c is None) == (d is None))
            if kind == "rs":
                need(tool == "jq" and i in versions and c and d)
                need(
                    a in (c, None)
                    and b in (d, None)
                    and (a_plus is None) == (b_plus is None)
                )
                linked.setdefault(service, []).append((row, flags))
                f = row[3]
                need(f["basis"] in (None, "spec", "status"))
                fields = [f["rev"], f["created"], f["copies"], f["basis"], f["limit"]]
                # The complete-field table only uses time differences within this service.
                data[service]["rs"].append(
                    [i, 2 if a else 1 if a_plus else 0, d, *fields]
                )
            else:
                need(
                    i in source
                    and tool == "metrics"
                    and a == c
                    and b == d
                    and a in (0, None)
                )
                n, total, requested = row[3:]
                need(requested == source[i]["window"] and source[i]["turn"] == t)
                data[service]["metrics"].append(
                    [i, d, n, total, requested, source[i]["reported"]]
                )
    for name, body in data.items():
        if name in linked:
            rows, flags = zip(*linked[name], strict=True)
            obs = layer["services"][name]
            body["status"] = status(rows, flags, obs)
            times = [r[4] for r in body["rs"] if r[4] is not None]
            for r in body["rs"]:
                if r[4] is not None:
                    r[4] -= min(times)
        else:
            body["status"] = {arm: ["absent"] for arm in setup.ARMS}
    return {
        "services": data,
        "requests": index,
        "pages": {
            str(i): [p["eligible"], p["other"], p["budget"], p["chars"]["D"]]
            for i, p in versions.items()
        },
    }


def evidence():
    source = audit.pages.q.verified()
    records = audit.pages.verified()
    counters = audit.prev.cpu.pages.verified()
    result = audit.verified()["result"]
    plan = setup.verified()
    index = request_index(trace.PAGE.read_text(encoding="utf8"))
    need(
        index.keys()
        == source.keys()
        == records.keys()
        == counters.keys()
        == plan["cases"].keys()
    )
    return {
        k: pack(
            source[k],
            records[k],
            counters[k],
            result["early"]["details"][k],
            index[k],
            plan["cases"][k],
        )
        for k in sorted(source)
    }


def attach_votes(rows, obj, plan, baseline):
    """Read only verified service choices and their one request per service."""
    answers = setup.values(obj["block"], plan)
    need(answers.keys() == rows.keys() == baseline["truth"].keys())
    for k, item in rows.items():
        targets = baseline["truth"][k]
        need(set(targets) <= set(item["services"]) and targets)
        item["truth"] = targets
        item["votes"] = {}
    for j, (k, run) in plan["jobs"].items():
        mark = obj["block"]["part"]["records"][j]["marks"]
        refs = None if mark is None else mark["refs"]
        if refs is not None:
            need(list(refs) == answers[k][run])
            need(
                all(
                    str(i) in rows[k]["requests"] and n in rows[k]["services"]
                    for n, i in refs.items()
                )
            )
        else:
            need(answers[k][run] is None)
        need(run not in rows[k]["votes"])
        rows[k]["votes"][run] = refs
    for arm in setup.ARMS:
        exact = []
        for k, item in rows.items():
            if all(
                set(item["votes"][arm + repeat] or {}) == set(item["truth"])
                for repeat in "12"
            ):
                exact.append(k)
        need(sorted(exact) == obj["comparison"]["arms"][arm]["exact_cases"])


def frames():
    from scripts import column_result

    rows = evidence()
    attach_votes(
        rows, column_result.verified(), setup.verified(), column_result.first.verified()
    )
    return rows


def render(rows):
    template = TEMPLATE.read_text(encoding="utf8")
    need(template.count(TAG) == 1)
    return template.replace(TAG, h.encode(rows).replace("<", r"\u003c"))


def main():
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("--create", action="store_true")
    args = cli.parse_args()
    text = render(frames())
    if args.create:
        with PAGE.open("x", encoding="utf8", newline="\n") as stream:
            stream.write(text)
    need(PAGE.read_text(encoding="utf8") == text)


if __name__ == "__main__":
    main()
