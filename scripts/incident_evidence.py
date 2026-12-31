"""R331. Compare two visibility cutoffs; keep RCA-100 records and answers local."""

import argparse
import json
from pathlib import Path

from scripts import incident_pair as pairs
from scripts import incident_window as w

h, require = w.h, w.require
OBSERVED = "a89c1752ada7e088fe185f641cc8000e90de1a3a0d1471e5b2f2a89eeeb50e76"
DOC = Path(__file__).resolve().parents[1] / "docs" / "INCIDENT_COVERAGE.json"
DIGEST = "aca56203eab1537fb85536c3deb4b9a3645675055c138d501a3c2cdd31ecc1d3"
MODES = ("trigger", "full")


def rate(alert, page, targets, fault):
    actual = set(targets)
    first = set(alert)
    visible = page or {}
    metrics = set(visible.get("entities", [])) | set(visible.get("tags", []))
    both = metrics | first
    traced = set(visible.get("traced", []))
    tests = {
        "alert": first,
        "metrics": metrics,
        "candidates": both,
        "trace": traced,
        "same": metrics & traced,
    }
    result = {
        "available": page is not None,
        "fault": bool(fault),
        "targets": len(actual),
        "multiple": len(actual) > 1,
        "candidate_count": len(both),
        "metric_count": visible.get("metrics", 0),
        "span_count": visible.get("spans", 0),
        "has_metrics": bool(visible.get("metrics")),
        "has_spans": bool(visible.get("spans")),
        "common": bool(metrics & traced),
        "edge_count": len(visible.get("edges", [])),
        "trace_added": len(traced - both),
        "has_edges": bool(visible.get("edges")),
        "target_redis_name": any("redis" in n.lower() for n in actual),
    }
    for label, group in tests.items():
        result[label + "_any"] = bool(actual & group)
        result[label + "_all"] = bool(actual and actual <= group)
    result["ready"] = bool(
        fault
        and result["has_metrics"]
        and result["has_spans"]
        and result["common"]
        and result["candidates_any"]
    )
    return result


def examine(record, gt, incident, group, mode):
    require(gt["case_id"] == gt["incident_id"] == incident)
    gt_names = w.names(gt["root_cause_entities"])
    fault = incident.split(".", 1)[0].split("-", 1)[1] in gt["root_cause_types"]
    steps = json.loads(gt["raw_ground_truth"])["reasoning"]["steps"]
    obs = record["files"]
    files = [obs.get(m + ".parquet") for m in ("metrics", "traces")]
    values = rate(record["alert"], record["pages"].get(mode), gt_names, fault)
    values.update(
        chain=bool(steps),
        steps=len(steps),
        checkpoints=sum(len(z["observability"]) for z in steps),
        steps_with_checks=sum(bool(z["observability"]) for z in steps),
    )
    return {
        "group": group,
        "incident": incident,
        "window": record["windows"].get(mode),
        "obs": h.digest(files) if all(files) else None,
        "values": values,
        "ready": values["ready"],
    }


def totals(rows):
    result = pairs.summary(rows)
    for group in ("all", "redis", "other"):
        hits = [v["values"] for v in rows if group == "all" or v["group"] == group]
        result[group].update(
            {k: sum(v[k] for v in hits) for k in hits[0] if k != "ready"}
        )
        for name in ("span_count", "metric_count", "candidate_count", "edge_count"):
            group_values = [v[name] for v in hits]
            result[group][name + "_range"] = [min(group_values), max(group_values)]
    return result


def measure(folder, data):
    require(h.digest(data) == OBSERVED)
    catalogue = h.get(folder / "answer_key/mapping.json")
    require(data["source"] == w.fingerprint(folder / "answer_key/mapping.json"))
    ids = w.sample(catalogue)
    require(set(data["observed"]) == set(ids))
    source = catalogue["task_to_case_id"]
    files = [folder / "answer_key" / (k + ".gt.json") for k in ids]
    truth = {k: h.get(g) for k, g in zip(ids, files, strict=True)}
    windows = {}
    for mode in MODES:
        rows = [
            examine(
                data["observed"][k],
                truth[k],
                source[k],
                "redis" if i < 4 else "other",
                mode,
            )
            for i, k in enumerate(ids)
        ]
        brief = totals(rows)
        if mode == "full":
            del brief["advance"]
        windows[mode] = brief
    return {
        "revision": w.REVISION,
        "observation_digest": OBSERVED,
        "selection_digest": w.ORDER,
        "scoring_digest": h.digest([w.fingerprint(q) for q in files]),
        "bytes": sum(q.stat().st_size for q in folder.rglob("*") if q.is_file()),
        "windows": windows,
    }


def verified():
    obj = h.get(DOC)
    require(h.digest(obj) == DIGEST and obj["observation_digest"] == OBSERVED)
    require(obj["revision"] == w.REVISION and obj["selection_digest"] == w.ORDER)
    require(obj["bytes"] < 512 * 1024**2)
    for mode in MODES:
        group = obj["windows"][mode]
        for k in (
            "ready",
            "metrics_any",
            "has_spans",
            "common",
            "candidates_any",
            "steps",
        ):
            require(group["all"][k] == group["redis"][k] + group["other"][k])
    t = obj["windows"]["trigger"]
    require(t["advance"] == (t["all"]["ready"] >= 8 and t["redis"]["independent"] >= 2))
    return obj


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument(
        "--folder", type=Path, help="optional local input folder with the pinned subset"
    )
    folder = parser.parse_args().folder
    result = verified()
    if folder is not None:
        require(measure(folder, w.collect(folder)) == result)
    for mode in MODES:
        values = result["windows"][mode]
        for group in ("all", "redis", "other"):
            r = values[group]
            print(
                mode,
                group,
                {
                    k: r[k]
                    for k in (
                        "n",
                        "ready",
                        "independent",
                        "has_metrics",
                        "has_spans",
                        "common",
                        "alert_any",
                        "candidates_any",
                        "same_any",
                    )
                },
            )
    print("advance", result["windows"]["trigger"]["advance"])
