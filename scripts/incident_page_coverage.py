"""Coverage of verified inspect receipts at two handoffs, without grading drafts.

Line numbers are inclusive and one-based. Command ranges precede filtering.
Stream ranges identify original container lines. Empty streams count separately.
Page outcomes describe subsequent successful reads in strictly later batches.
"""

from collections import Counter, defaultdict

from triage import incident_pages as pages
from triage import incident_query as view


def _coordinates(source, words):
    """Map concatenated rows to streams, in spec order, skipping empty streams."""
    pod = words[1]
    if len(words) == 3:
        names = words[2:]
    else:
        pods = source["resources"]["pods"]
        spec = next(p["spec"] for p in pods if p["metadata"]["name"] == pod)
        names = [c["name"] for c in spec["containers"]]
    logs = source["logs"]
    keys = [f"{pod} {name}" for name in names if logs[f"{pod} {name}"]]
    result = []
    for key in keys:
        data = logs[key]
        count = len(data.splitlines())
        result.extend((key, i) for i in range(1, count + 1))
        # Joining an already LF-terminated stream can add a synthetic blank.
        if key != keys[-1] and len((data + "\n").splitlines()) > count:
            result.append(None)
    return result


def _read(source, row, text, batch):
    item = {k: row[k] for k in ("issued", "arguments", "ok")}
    item.update(batch=batch, streams={}, ranges=[], next_args=None, remaining=0)
    if not row["ok"]:
        return item, set(), set()
    args = row["arguments"]
    ok, body, meta = pages.describe(source, args)
    if not ok or body != text:
        raise ValueError("incident page text mismatch")
    item.update(meta)
    words = args["command"].split()
    _, raw = view._fetch(source, words)
    lines = raw.splitlines()
    match = args.get("include", "")
    nums = [n for n, s in enumerate(lines, 1) if match in s][args.get("skip", 0) :]
    nums = nums[: max(0, args.get("take", len(nums)))]
    end = len(nums) - meta["remaining"]
    reported = [n for lo, hi in meta["ranges"] for n in range(lo, hi + 1)]
    if not 0 <= end <= len(nums) or reported != nums[:end]:
        raise ValueError("incident page range mismatch")
    if meta["next_args"]:
        content, separator, _ = text.rpartition("\n")
        if not separator or content != "\n".join(lines[n - 1] for n in reported):
            raise ValueError("incident page content mismatch")
    if words[0] != "logs":
        return item, set(), set()
    coords = _coordinates(source, words)
    if len(coords) != len(lines):
        raise ValueError("unknown log coordinates")
    shown = {coords[n - 1] for n in nums[:end]} - {None}
    tail = {coords[n - 1] for n in nums[end:]} - {None}
    streams = defaultdict(list)
    for key, number in sorted(shown):
        streams[key].append(number)
    item["streams"] = {key: pages._ranges(ns) for key, ns in streams.items()}
    return item, shown, tail


def _snapshot(reads, seen, sizes):
    outcomes = []
    cost = set()
    for item, _, tail in reads:
        if not item["next_args"]:
            continue
        args = item["arguments"]
        exact, same_range, changed, prior = [], [], [], set()
        for query, lines, rest in reads:
            if query["batch"] <= item["batch"]:
                prior.update(lines)
                continue
            if not query["ok"]:
                continue
            other = query["arguments"]
            if other == item["next_args"]:
                exact.append(query["issued"])
            elif tail and tail == lines | rest:
                same_range.append(query["issued"])
            if other["command"].split() == args["command"].split() and other.get(
                "include", ""
            ) != args.get("include", ""):
                changed.append(query["issued"])
        cost.update(exact)
        outcomes.append(
            {
                "issued": item["issued"],
                "exact": exact,
                "same_range": same_range,
                "changed_filter": changed,
                "already_covered": len(tail & prior),
                "covered_later": len((tail & seen) - prior),
                "missing": len(tail - seen),
            }
        )
    counts = Counter(key for key, _ in seen)
    return {
        "queries": len(reads),
        "success": sum(q["ok"] for q, _, _ in reads),
        "covered_lines": len(seen),
        "total_lines": sum(sizes.values()),
        "full_streams": sum(counts[key] == size for key, size in sizes.items() if size),
        "total_streams": sum(bool(size) for size in sizes.values()),
        "empty_streams": sum(not size for size in sizes.values()),
        "paged": len(outcomes),
        "continued": sum(bool(p["exact"]) for p in outcomes),
        "continuation_reads": len(cost),
        "changed_filter": sum(bool(p["changed_filter"]) for p in outcomes),
        "incomplete": sum(bool(p["missing"]) for p in outcomes),
        "pages": outcomes,
    }


def audit(source, pairs):
    """Consume incident_blind.checked(..., paged=True) output in receipt order.

    new_lines uses receipt order. already_covered includes concurrent reads.
    continued counts prompts with a later exact request. continuation_reads
    counts distinct successful requests, even if several prompts match one.
    same_range lists nonexact requests for the same set of pending stream
    lines before pagination. They need not deliver all those lines at once.
    changed_filter means a changed include for the same command. incomplete
    counts tails still missing any original line, regardless of query path.
    """
    sizes = {k: len(v.splitlines()) for k, v in source["logs"].items()}
    seen, reads = set(), []
    result = {"queries": [], "findings": "unknown", "report": "unknown"}
    for row, text, batch in pairs:
        if row["tool"] == "handoff":
            if row["ok"]:
                stage = row["arguments"]["stage"]
                result[stage] = _snapshot(reads, seen, sizes)
                if stage == "report":
                    break
        elif row["tool"] == "inspect":
            item, shown, tail = _read(source, row, text, batch)
            item.update(log_lines=len(shown), new_lines=len(shown - seen))
            result["queries"].append(item)
            seen.update(shown)
            reads.append((item, shown, tail))
        else:
            raise ValueError("unknown incident tool")
    return result
