"""R389. Replay frozen deployment-marker criteria. Keep only count summaries."""

import argparse
import io
import re
from importlib.metadata import version
from random import Random

from scripts import template_shift as shift
from scripts import veto_logs as prior

h, need = shift.h, shift.need
DOC = shift.DOC.with_name("STARTUP_WINDOW.json")
DIGEST = "95ef2b7345b098279d8b07c20aace2fdd35a4d62cd0d80a56c89976ec8bb97f6"
STRONG = re.compile(
    r"\b(?:listening on|starting to listen|(?:server|service|application) started|starting (?:the )?(?:[a-zA-Z0-9_-]+ )?(?:service|server))\b",
    re.IGNORECASE,
)
WEAK = re.compile(
    r"\b(?:profiler|profiling|tracing) (?:enabled|disabled)\b", re.IGNORECASE
)
RULES = {"early": 1, "main": 2, "late": 3, "loose": 2}


def kind(text):
    if STRONG.search(text):
        return 1
    return 2 if WEAK.search(text) else 0


def decision(windows, method):
    j = RULES[method]
    active = [k for k, v in windows.items() if v[j][1]]
    if not active:
        return None, "none"
    if len(active) > 1:
        return None, "multiple"
    name = active[0]
    size, starts, _ = windows[name][j - 1]
    if size == 0 and method != "loose":
        return None, "no_baseline"
    if starts:
        return None, "repeated"
    return name, "unique"


def summary(windows):
    choices, reasons = {}, {}
    for method in RULES:
        choices[method], reasons[method] = decision(windows, method)
    return {"windows": windows, "choices": choices, "reasons": reasons}


def signals(slices):
    result = {}
    for name, entry in slices.items():
        stats = []
        for segment in entry[2:6]:
            kinds = [kind(v) for _, v, _ in segment]
            stats.append([len(segment), kinds.count(1), kinds.count(2)])
        result[name] = stats
    return summary(result)


def overlap(windows, base):
    from drain3.drain import Drain

    d = Drain(depth=4, sim_th=0.4)
    for _, text, _ in windows[0]:
        d.add_log_message(text)
    unknown = [0, 0, 0]
    for _, text, _ in windows[4]:
        if d.match(text, full_search_strategy="always") is None:
            unknown[kind(text)] += 1
    need(sum(unknown) == base["unknown"][3])
    return unknown


def modify(row, value):
    if not row.get("diff"):
        return row
    dist = row["diff"]["drain"].copy()
    dist[2] = [value, 1]
    return {**row, "diff": {**row["diff"], "drain": dist}}


def project(rows, name, replacement):
    updated = {**rows, name: replacement}
    return {
        "pick": shift.choose(updated, "drain"),
        "score": list(shift.grade(replacement, "drain").as_integer_ratio())
        if "diff" in replacement
        else None,
    }


def perturb(k, windows, rows, name):
    first = windows[4]
    marked = {i for i, (_, text, _) in enumerate(first) if kind(text)}
    need(marked)
    selected = set(Random("shift389/" + k).sample(range(len(first)), len(marked)))
    ref = rows[name]
    need(ref == shift.analyze(windows))
    report = {"name": name, "base": project(rows, name, ref)}
    for v in (0, 1):
        report[f"limit{v}"] = project(rows, name, modify(ref, v))
    for m, removed in (("drop", marked), ("random", selected)):
        filtered = [record for i, record in enumerate(first) if i not in removed]
        after = shift.analyze([*windows[:4], filtered, *windows[5:]])
        report[m] = {
            "removed": len(removed),
            "marked": len(marked & removed),
            "removed_hits": sum(first[i][2] for i in removed),
            "remaining": len(filtered),
            **project(rows, name, after),
        }
    return report


def source(module, series, prefix, seed, templates, progress):
    import pyarrow.parquet as pq

    reader = module.Reader()

    def read(name, columns):
        return pq.read_table(io.BytesIO(reader.parquet(name)), columns=columns)

    ix = read("cases.parquet", ["case", "dataset", "inject_time", "n_logs"])
    cases = sorted(
        (row for row in ix.to_pylist() if row["dataset"] == series),
        key=lambda x: x["case"],
    )
    Random(seed).shuffle(cases)
    names = shift.logs.candidates()
    refs = module.verified()
    need(len(cases) == len(refs))
    result = {}
    for i, case in enumerate(cases, 1):
        k = f"{prefix}{i:03d}"
        data = read(
            case["case"] + "/logs.parquet", ["timestamp", "container_name", "message"]
        )
        need(case["n_logs"] == data.num_rows)
        windows = shift.slices(data, case["inject_time"], names, refs[k])
        item = signals(windows)
        if templates is not None:
            rows = templates[k]
            item["cross"] = {
                s: overlap(windows[s], r) for s, r in rows.items() if "diff" in r
            }
            winner = item["choices"]["main"]
            item["effect"] = (
                perturb(k, windows[winner], rows, winner) if winner else None
            )
        result[k] = item
        del windows, data
        if progress:
            progress(k)
    return result


def collect(progress=None):
    need(version("drain3") == "0.9.11")
    templates = shift.verified()["tables"]
    u = source(shift.logs, "RE3-OB", "u", shift.logs.s.SEED, templates, progress)
    q = source(prior, "RE2-OB", "q", prior.q.SEED, None, progress)
    return {"source": [shift.DIGEST, prior.DIGEST], "tickets": {**u, **q}}


def verified():
    d = h.get(DOC)
    need(h.digest(d) == DIGEST and d["source"] == [shift.DIGEST, prior.DIGEST])
    tickets = d["tickets"]
    base = shift.verified()
    need(tickets.keys() == set(base["tables"]) | set(prior.verified()))
    names = set(shift.logs.candidates())
    for k, item in tickets.items():
        windows = item["windows"]
        need(windows.keys() == names)
        for seq in windows.values():
            need(
                len(seq) == 4
                and all(n >= a + b and a >= 0 and b >= 0 for n, a, b in seq)
            )
        for field, val in summary(windows).items():
            need(item[field] == val)
        if k.startswith("u"):
            rows = base["tables"][k]
            need(item["cross"].keys() == {s for s, r in rows.items() if "diff" in r})
            for s, row in rows.items():
                need(row["counts"][2:6] == [a[0] for a in windows[s]])
                if s in item["cross"]:
                    need(sum(item["cross"][s]) == row["unknown"][3])
                    need(
                        all(
                            x <= y
                            for x, y in zip(
                                item["cross"][s][1:], windows[s][2][1:], strict=True
                            )
                        )
                    )
            winner = item["choices"]["main"]
            effect = item["effect"]
            need(bool(effect) == bool(winner))
            if effect:
                need(
                    effect["name"] == winner
                    and effect["base"]["pick"] == base["picks"][k]["drain"]
                )
                n, a, b = windows[winner][2]
                for mode in ("drop", "random"):
                    edit = effect[mode]
                    need(edit["removed"] == a + b == n - edit["remaining"])
                    need(
                        0 <= edit["marked"] <= a + b
                        and 0 <= edit["removed_hits"] <= a + b
                    )
                    if not edit["remaining"] >= 10:
                        need(edit["score"] is None)
    return tickets


if __name__ == "__main__":
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("--rebuild", action="store_true")
    data = verified()
    if cli.parse_args().rebuild:
        need(collect() == h.get(DOC))
    print(len(data))
