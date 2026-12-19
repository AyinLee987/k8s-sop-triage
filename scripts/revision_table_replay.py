"""Read-only comparison at the actual issue positions. Do not print any parameters or replies."""

from __future__ import annotations

import json
from collections import Counter

from scripts import redecision
from triage import (
    decision_drift,
    drift_repair,
    drift_revision,
    holmes_io,
    revision_projection,
)
from triage.redecision import require


def _audit(prefix, n, first):
    opt = {"issued": n, "compacted": False}
    jq = drift_repair.preview_revision_query(prefix, **opt)
    table = drift_repair.preview_revision_table(prefix, **opt)
    total = Counter(origins=1, first=int(first), jq_candidates=int(jq.params is not None))
    if table.replacement is None:
        total["held"] += 1
        return total
    checked = drift_revision.compare(prefix, **opt, replacement=table.replacement)
    require(checked.get("column_edit") == "escape_revision" and checked["position"] == table.position)
    require(checked["before"] == ["metadata_path"] and not checked["after"])
    require(not checked["changes"] and not checked["peers_changed"] and not checked["tool_changed"])
    original = prefix[-1]["tool_calls"][table.position - 1]["function"]
    before = holmes_io.parse_object(original["arguments"])
    cols = before["columns"].split(",")
    alias, sep, path = cols[table.column - 1].partition(":")
    require(sep and path == revision_projection._REV)
    cols[table.column - 1] = alias + ":" + revision_projection.ESCAPED_REV
    after = holmes_io.parse_object(table.replacement["arguments"])
    require(holmes_io._same_json(after, {**before, "columns": ",".join(cols)}))
    filtered = bool(before.get("filter_pattern"))
    require(checked["confirm"] == (["row_filter"] if filtered else []))
    total.update(
        table_candidates=1,
        first_table=int(first),
        filter_review=int(filtered),
        both=int(jq.params is not None),
    )
    # A different header preserves the field set but not the proposed one-column fix.
    cols[table.column - 1] = "changed_" + cols[table.column - 1]
    damaged = {**table.replacement, "arguments": json.dumps({**after, "columns": ",".join(cols)})}
    require("column_edit" not in drift_revision.compare(prefix, **opt, replacement=damaged))
    total["alias_rejected"] += 1
    return total


def collect():
    totals = Counter()
    for _, history, _ in redecision.histories():
        full = decision_drift.locate(history, compacted=False)
        require(full and full["last"] == "answer")
        first = {v["issued"] for v in decision_drift.first_verified(full)}
        totals["runs"] += 1
        for i, msg in enumerate(history):
            if not msg.get("tool_calls"):
                continue
            prefix = history[: i + 1]
            step = decision_drift.pending(prefix, compacted=False)
            require(step)
            totals["batches"] += 1
            for row in step.get("metadata_checks", ()):
                n = row["issued"]
                totals.update(_audit(prefix, n, n in first))
    return totals


def stream_audit(source):
    """Bind each detached preview before the first simulated call in its batch."""
    import os
    from importlib.metadata import version

    from scripts import drift_proposal_scope as scope
    from scripts import drift_stream_replay as playback
    from scripts import incident_stream_replay as stream

    class Probe(playback._Probe):
        def __init__(self, *args, **kwargs):
            super().__init__(*args, **kwargs)
            self.numbers = {}
            self.ready = {}
            self.facts = {}
            self.deltas = []

        def choose(self, history, message, *, compacted, tools):
            original = super().choose(history, message, compacted=compacted, tools=tools)
            if not message.tool_calls:
                return original
            delta = self.first_request_changes(history, message, compacted=compacted)
            require(delta and delta["turn"] == self.observed)
            self.deltas.append(delta)
            wire = stream.loop.dispatch_response._snapshot(message)[0]
            for call in wire["tool_calls"]:
                self.numbers[call["id"]] = len(self.numbers) + 1
            for item in self.current.get("metadata_checks", ()):
                n = item["issued"]
                require(n not in self.facts and n in {self.numbers[c["id"]] for c in wire["tool_calls"]})
                offer = self.preview_revision_table(history, message, issued=n, compacted=compacted)
                require(offer is not None)
                self.facts[n] = offer.summary()
                if offer.replacement:
                    r = drift_revision.compare(
                        [*history, wire], issued=n, compacted=False, replacement=offer.replacement
                    )
                    require(r.get("column_edit") == "escape_revision" and r["position"] == offer.position)
                    require(bool(r["confirm"]) == (offer.state == "review_row_filter"))
            for call in wire["tool_calls"]:
                self.ready[call["id"]] = self.observed
            return original

    class Run(playback._Replay):
        def _capture(self, *args, **kwargs):
            require(self.observer is None)
            self.observer = Probe(*args, **kwargs)
            return self.observer

        def _invoke(self, *, tool_to_call, **kwargs):
            require(self.observer.ready.pop(tool_to_call.id) == self.calls == self.observer.observed)
            return super()._invoke(tool_to_call=tool_to_call, **kwargs)

    require(os.environ.get("LITELLM_LOCAL_MODEL_COST_MAP") == "True")
    require(all(version(k) == v for k, v in stream.loop._VERSIONS.items()))
    plain = stream.loop._compile(source, False)
    observed = stream.loop._compile(source, True, shadow=True)
    counts = Counter()
    # Frozen offline coordinates from stage 916, used only after both passes.
    omissions = set()
    for run, history, archive in redecision.histories():
        before = stream._Replay(history, archive)
        after = Run(history, archive)
        sizes = before.drive(plain)
        require(before.observer is None and after.drive(observed) == sizes)
        require(before.issued == after.issued and before.receipts == after.receipts)
        require(not after.observer.ready and len(after.observer.numbers) == sizes["tool_replies"])
        report = decision_drift.locate(history, compacted=False)
        playback.check(after.observer.steps, report)
        positions = [i for i, m in enumerate(history) if m["role"] == "assistant"]
        expected = {}
        for item in report.get("metadata_checks", ()):
            n = item["issued"]
            prefix = history[: positions[item["turn"] - 1] + 1]
            summary = drift_repair.preview_revision_table(prefix, issued=n, compacted=False).summary()
            expected[n] = summary
            counts[summary["state"]] += 1
        require(holmes_io._same_json(list(after.observer.facts.values()), list(expected.values())))
        require(list(after.observer.facts) == list(expected))
        expected_deltas = [[] for _ in range(sizes["batches"])]
        for row in scope.inspect(history):
            for item in row["peers"]:
                source_row = {key: row[key] for key in ("turn", "issued", "kind", "target")}
                expected_deltas[item["turn"] - 1].append({"source": source_row, "current": item})
        for t, (actual, expected_links) in enumerate(
            zip(after.observer.deltas, expected_deltas, strict=True), 1
        ):
            require(actual["turn"] == t)
            actual_links = [{"source": v["source"], "current": v["current"]} for v in actual["links"]]
            require(holmes_io._same_json(actual_links, expected_links))
            counts["scope_checks"] += 1
            counts["scope_nonempty"] += int(bool(actual_links))
            counts["scope_links"] += len(actual_links)
            for link in actual_links:
                if detail := link["current"].get("revision_request"):
                    counts["revision_" + detail["target"]] += 1
                    if detail["target"] == "not_projected":
                        omissions.add((run, link["source"]["issued"], link["current"]["issued"]))
        counts.update(
            {
                k if k in {"batches", "runs", "tool_replies", "reordered_batches"} else "archived_" + k: v
                for k, v in sizes.items()
            }
        )
    require(counts["runs"] == len(stream.trial.trajectory_cost.FILES))
    require(omissions == {("FL02-r2", 6, 8), ("FL06-r2", 6, 7), ("FL06-r3", 5, 7), ("FL09-r3", 8, 10)})
    return counts


if __name__ == "__main__":
    import argparse
    from pathlib import Path

    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("--source", type=Path)
    opt = cli.parse_args()
    try:
        result = stream_audit(opt.source) if opt.source else collect()
        print(json.dumps(result, sort_keys=True))
    except Exception:  # noqa: BLE001
        raise SystemExit("Could not verify the release edit comparison.") from None
