"""Run HolmesGPT on several scenarios, several times each, and summarise how stable the results are.

  python scripts/holmes_batch.py --split dev --repeats 3 [--scenarios R01,R06] [--tag baseline]

Each run goes through scripts/holmes_pilot.py (inject -> ask HolmesGPT -> reset), one at a time.
Output: results/holmes_batch/<tag>/runs.jsonl (one line per run) and summary.md.

Grading here is PROVISIONAL: HolmesGPT answers in free text, so a run counts as "auto_correct" when the
answer names the expected cause (accept_cause_keywords) and quotes at least one key_evidence string.
Every answer is kept, so runs can be re-graded once the structured-output adapter exists (ISSUES E-010).
Holdout scenarios are refused unless --finalize is given.

Two clusters at once (docs/PARALLEL.md): start one batch per cluster with the same arguments and tag, and --shard 1/2 on
one, --shard 2/2 on the other. Run (scenario, repeat) goes to shard (index of the scenario + repeat) mod n, so each
scenario's repeats alternate between the clusters (a cluster that is a little slower cannot pass for a harder scenario).
Each shard keeps its own runs-shard<k>of<n>.jsonl; after every run it rewrites runs.jsonl and summary.md as the union of
all the shard files, so the tag reads the same as an unsharded batch. Every record says which cluster ran it.
"""
from __future__ import annotations

import argparse
import json
import os
import re
import statistics
import subprocess
import sys
import time
from hashlib import sha256
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO))

from triage import (
    boutique_noise,
    cart_experiment,
    coach_experiment,
    endpoint_experiment,
    experiment_identity,
    holmes_io,
    log_precision,
    pilot_status,
    prompt_frame,
    scenario_selection,
    traffic_scope,
    v4_batch,
    v4_inputs,
)
from triage.batch_journal import Journal
from triage.holmes_io import write_atomic
from triage.lifecycle import load_noises, load_scenarios


def pick_noise(mode: str, sc_id: str, rep: int, *, boutique=False) -> list[str]:
    catalog = [] if mode in ("", "none") else load_noises()
    return boutique_noise.choose(mode, sc_id, rep, catalog, boutique=boutique)


def _blame_keywords(noises):
    """Freeze the exact draw order. A bad keyword must fail before a paid pilot starts."""
    words = []
    for noise in noises:
        keywords = noise.get("blame_keywords", [])
        if not isinstance(keywords, list) or not all(isinstance(k, str) and k.strip() for k in keywords):
            raise ValueError("expected a list of nonempty noise blame_keywords")
        words.extend(keywords)
    return tuple(words)


def _noise_draws(mode, plan, all_sc, journal, existing, staged, inputs):
    """Resolve the entire batch before any reservation, including jobs on other shards."""
    enabled = mode not in ("", "none")
    has_boutique = enabled and any(all_sc[sid].get("app") == "boutique" for sid, _ in plan)
    field = boutique_noise.VERSION_FIELD
    recorded = journal.manifest.is_file()
    saved = holmes_io.read_response(journal.manifest) if recorded else {}
    previous = saved.get("plan") if recorded else {}
    if recorded and (saved.get("version") != 2 or not isinstance(previous, dict)):
        sys.exit("expected journal v2 with a valid batch plan")
    # Never silently resample a historical three-candidate draw from a smaller population.
    legacy = (recorded and field not in previous) or (not recorded and bool(existing))
    revision = {field: boutique_noise.VERSION} if has_boutique and not legacy else {}
    catalog = inputs.catalog
    rows = existing + staged
    if any(not isinstance(r.get("scenario"), str) or type(r.get("repeat")) is not int for r in rows):
        sys.exit("invalid batch result identity")
    done = {(r["scenario"], r["repeat"]) for r in rows if not r.get("error")}
    selected = {}
    for sid, rep in plan:
        job = sid, rep
        if legacy and job in done:
            continue
        boutique = all_sc[sid].get("app") == "boutique"
        try:
            candidates = catalog
            if inputs.blocked and inputs.binding and sid in inputs.binding["cases"]:
                candidates = inputs.binding["noise"]
            names = boutique_noise.choose(mode, sid, rep, candidates, boutique=boutique and not legacy)
        except ValueError as exc:
            sys.exit(str(exc))
        # A completed, staged answer still needs publishing even if another historical
        # slot would require a lab-only workload. Never reserve behind such a slot.
        selected[job] = None if boutique and not set(names) <= boutique_noise.WORKLOADS.keys() else names
    for row in rows:
        job = row["scenario"], row["repeat"]
        if (field in row) != bool(revision) or (
            revision and (row[field] != revision[field] or row.get("noise") != selected.get(job))
        ):
            sys.exit("inconsistent noise selection. Restore the original batch plan")
    # Do not re-read the catalog after a pilot returns. The question, answer and paid usage
    # must still reach publication if a later catalog read would fail or return other keywords.
    by_id = {n["id"]: n for n in catalog}
    try:
        keywords = {job: _blame_keywords(by_id[name] for name in names)
                    for job, names in selected.items() if not inputs.blocked and names is not None and job not in done}
    except ValueError as exc:
        sys.exit(str(exc))
    return revision, selected, keywords


def grade(answer_text: str, expected: dict, noise_ids: list[str] | None = None,
          noise_keywords: tuple[str, ...] | None = None) -> dict:
    low = answer_text.lower()
    if noise_keywords is None:
        noise_keywords = _blame_keywords(load_noises(noise_ids)) if noise_ids else ()
    noise_named = [k for k in noise_keywords if k.lower() in low]
    # scenarios with several root causes (answer.also): every one of them has to be named
    parts = []
    for cause in [expected, *expected.get("also", [])]:
        name = (cause.get("object") or {}).get("name", "")
        cause_hits = [k for k in cause.get("accept_cause_keywords", []) if k.lower() in low]
        evidence_hits = [k for k in cause.get("key_evidence", []) if k.lower() in low]
        parts.append({"object": name, "object_mentioned": bool(name) and name.lower() in low, "cause_hits": cause_hits,
                      "evidence_hits": evidence_hits, "ok": bool(cause_hits) and bool(evidence_hits)})
    out = {
        "object_mentioned": parts[0]["object_mentioned"],
        "cause_hits": parts[0]["cause_hits"],
        "evidence_hits": parts[0]["evidence_hits"],
        "auto_correct": all(p["ok"] for p in parts),
        # the answer names a noise object: read it to see whether it blamed the noise or just listed it as checked
        "noise_named": noise_named,
    }
    if len(parts) > 1:
        out["root_causes"] = parts
    if expected.get("not_cause"):
        # a real anomaly that is not the cause: naming it is fine, blaming it is not. Keywords cannot tell, so read these.
        out["decoy_named"] = [d["name"] for d in expected["not_cause"] if d["name"].lower() in low]
    return out


def parse_shard(text: str) -> tuple[int, int]:
    """'k/n' -> (k, n) with 1 <= k <= n."""
    try:
        k, n = (int(x) for x in text.split("/"))
    except ValueError:
        raise SystemExit(f"--shard must look like 1/2, not {text!r}")
    if not 1 <= k <= n:
        raise SystemExit(f"--shard {text}: need 1 <= k <= n")
    return k, n


def shard_of(ids: list[str], sc_id: str, rep: int, n: int) -> int:
    """Which shard (1..n) runs this (scenario, repeat): the repeats of each scenario alternate between the shards."""
    return (ids.index(sc_id) + rep) % n + 1


def shard_files(out_dir: Path) -> list[Path]:
    return sorted(out_dir.glob("runs-shard*of*.jsonl"))


def read_runs(path: Path) -> list[dict]:
    if path.is_symlink():
        sys.exit("unexpected batch index link")
    return [holmes_io.parse_object(l) for l in path.read_bytes().splitlines() if l.strip()] if path.exists() else []


def _shard_rows(out_dir: Path, plan: list[tuple[str, int]]) -> list[dict]:
    by_key = {(r["scenario"], r["repeat"]): r for f in shard_files(out_dir) for r in read_runs(f)}
    order = {key: i for i, key in enumerate(plan)}
    return sorted(by_key.values(), key=lambda r: order.get((r["scenario"], r["repeat"]), len(order)))


def merge_shards(out_dir: Path, ids: list[str], plan: list[tuple[str, int]], *, journal=None) -> list[dict]:
    """runs.jsonl and summary.md = the union of the shard files, in plan order."""
    runs = _shard_rows(out_dir, plan)
    write_atomic(out_dir / "runs.jsonl", "".join(json.dumps(r, ensure_ascii=False) + "\n" for r in runs))
    write_atomic(out_dir / "summary.md", summarise(runs, ids, journal=journal))
    return runs


def _feedback_mode(enabled: bool) -> str | None:
    if not enabled:
        return None
    from triage import log_feedback

    return log_feedback.MODE


# A receipt is checked on initial dispatch and again on recovery, including for
# inactive policies. One registry keeps these checks in sync for all three paths.
_COUNTED = {
    "endpoint_feedback": ("EndpointSlice", endpoint_experiment),
    "cart_feedback": ("Cart", cart_experiment),
    "coach_feedback": ("Coach", coach_experiment),
}


def _modes(options):
    coach = options.get("coach_feedback")
    if coach is True:  # Existing programmatic callers selected v1 with a boolean.
        coach = coach_experiment.feedback.MODE
    if coach is not False and coach is not None and coach not in coach_experiment.feedback.MODES:
        raise ValueError("unsupported coach feedback version")
    if sum(bool(options.get(key)) for key in (*_COUNTED, "log_feedback")) > 1:
        raise ValueError("choose one feedback adapter")
    return {
        policy.MODE: coach if policy is coach_experiment else policy.feedback.MODE
        for key, (_, policy) in _COUNTED.items() if options.get(key)
    }


def _pilot_flag(key, mode):
    if key == "coach_feedback" and mode == coach_experiment.feedback.ARGUMENT_MODE:
        return "--coach-feedback-v2"
    return "--" + key.replace("_", "-")


def _assertion_mode(enabled: bool) -> str | None:
    if not enabled:
        return None
    from triage import log_assertions

    return log_assertions.MODE


def monitor_plan(ids, scenarios) -> dict:
    # The same scenario ID can be retained while its delay changes between dispatches.
    try:
        delays = {sid: traffic_scope.investigation_delay(scenarios[sid]) for sid in ids
                  if scenarios[sid].get("app") == "boutique"}
    except ValueError as error:
        sys.exit(str(error))
    return {**traffic_scope.revisions(), "investigate_after_s": delays} if delays else {}


def expected_clock(sc: dict) -> str | None:
    if sc.get("app") != "boutique":
        return None
    return traffic_scope.SINCE if traffic_scope.investigation_delay(sc) else traffic_scope.POLL_WAIT


def _matches_monitor(data: dict, basis: str) -> bool:
    from triage.grading_observation import matches_monitor

    return matches_monitor(data, basis)


def _check_adoption(journal, row, scenario):
    from triage import observation_stats

    basis = expected_clock(scenario)
    if basis and not observation_stats.current(row.get("before"), basis):
        sys.exit("different or unverified Boutique traffic scope, summary or observation revision; use a new tag")
    answer = journal._target(row)
    if answer.is_symlink() or not answer.is_file():
        return  # The journal rejects a missing or linked artifact before adopting any results.
    data = holmes_io.read_response(answer)
    for label, policy in _COUNTED.values():
        if policy.marked(data):
            sys.exit(f"cannot adopt historical {label} feedback into an ordinary batch")
    if _route_problem(data, None):
        sys.exit("cannot adopt historical route count results into an ordinary batch")
    if prompt_frame.RECEIPT in data or prompt_frame.expected(data.get("frame"), data.get("prompt_version")):
        sys.exit("cannot adopt unregistered bare V3/V4 results. Choose a new tag")
    if basis is None:
        return
    from triage.reviewer import digest

    if not _matches_monitor(data, basis) or digest(data["before"]) != digest(row.get("before")):
        sys.exit("different or unverified Boutique observation revision or clock; use a new tag")


def _route_count_mode(enabled: bool, compact: bool = False) -> str | None:
    if enabled and compact:
        raise ValueError("choose either --route-counts or --slow-checkout-count")
    if not (enabled or compact):
        return None
    from triage import route_prompt

    return route_prompt.COMPACT_MODE if compact else route_prompt.MODE


def _route_problem(data, mode):
    from triage import route_prompt

    if mode is None:
        return "unexpected_route_count_mode" if route_prompt.marked(data) else None
    if data.get("route_count_mode") != mode:
        return "unexpected_route_count_mode"
    if data.get("prompt_version") != "v4":
        return "unexpected_prompt_version"
    return None if route_prompt.valid_record(data) else "invalid_route_counts"


def _check_route_index(row, mode):
    """Reject mixed or incomplete metadata before publishing a staged or legacy result."""
    if mode is None:
        mismatch = _route_problem(row, None)
    else:
        mismatch = not row.get("error") and (
            row.get("route_count_mode") != mode or type(row.get("route_counts_available")) is not bool
            or "route_counts" in row
        )
    if mismatch:
        sys.exit("batch parameters changed or route count metadata is inconsistent; choose a new tag")


def run_one(sc_id: str, out: Path, max_steps: int, noise_ids: list[str], skills: str = "", frame: str = "prod", metrics: bool = False,
            prompt: str = "auto", allow_test: bool = False, *, model: str | None = None, log_window_ms: bool = False,
            sample_dir: Path | None = None, log_feedback: bool = False, log_assertions: bool = False,
            bare_version: str | None = None, v4_input_sha256: str | None = None,
            route_counts: bool = False, slow_checkout_count: bool = False, clock_basis: str | None = None,
            endpoint_feedback: bool = False, cart_feedback: bool = False, coach_feedback: bool | str | None = False) -> dict:
    modes = _modes({"endpoint_feedback": endpoint_feedback, "cart_feedback": cart_feedback,
                    "coach_feedback": coach_feedback, "log_feedback": log_feedback})
    started = time.monotonic()
    rec = {"scenario": sc_id, "noise": noise_ids, "exit": None, "wall_s": 0,
           "answer_file": str(out.relative_to(REPO))}
    rec.update(modes)
    if out.exists() or out.is_symlink():
        return {**rec, "error": "existing_output"}
    cmd = [sys.executable, str(REPO / "scripts" / "holmes_pilot.py"), sc_id,
           "--max-steps", str(max_steps), "--out", str(out), "--noise", ",".join(noise_ids),
           "--skills", skills, "--frame", frame, "--prompt", prompt, *(["--metrics"] if metrics else []),
           *(["--allow-test"] if allow_test else [])]
    if v4_input_sha256 is not None:
        if not v4_inputs.valid_digest(v4_input_sha256):
            return {**rec, "error": "unexpected_v4_inputs"}
        cmd += ["--v4-input-sha256", v4_input_sha256]
    if model is not None:
        cmd += ["--model", model]
    if log_window_ms:
        cmd.append("--log-window-ms")
    feedback_mode = _feedback_mode(log_feedback)
    if log_feedback:
        cmd.append("--log-feedback")
    for key, (_, policy) in _COUNTED.items():
        if policy.MODE in modes:
            cmd.append(_pilot_flag(key, modes[policy.MODE]))
    assertion_mode = _assertion_mode(log_assertions)
    if log_assertions:
        cmd.append("--log-assertions")
    route_mode = _route_count_mode(route_counts, slow_checkout_count)
    if route_mode:
        cmd.append("--slow-checkout-count" if slow_checkout_count else "--route-counts")
    if sample_dir is not None:
        cmd += ["--sample-dir", str(sample_dir)]
    try:
        proc = subprocess.run(cmd, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=2400, check=False)
        rec["exit"] = proc.returncode
        failure = "pilot_exit" if proc.returncode else None
        if stage := pilot_status.stage(proc.returncode):
            rec[pilot_status.FIELD] = stage
    except subprocess.TimeoutExpired:
        # A pilot can write a result and then time out during reset. Account for it, never grade it.
        failure = "pilot_timeout"
    except OSError:
        return {**rec, "error": "pilot_start", "wall_s": round(time.monotonic() - started)}
    rec["wall_s"] = round(time.monotonic() - started)
    try:
        payload = holmes_io.read_payload(out)
        data = holmes_io.parse_object(payload)
        answer_digest = sha256(payload).hexdigest()
        del payload
    except (ValueError, OSError, RecursionError):
        return {**rec, "error": failure or "invalid_output", "usage_incomplete": True}
    usage = holmes_io.usage(data)
    rec.update({key: usage.get(key) for key in holmes_io.USAGE_FIELDS})
    failure = failure or holmes_io.problem(data)
    if failure:
        return {**rec, "error": failure, "usage_incomplete": True}
    bare = bare_version or prompt_frame.expected(frame, data.get("prompt_version") if prompt == "auto" else prompt)
    if not prompt_frame.matches(data, bare) or (frame == "none" and data.get("frame") != "none"):
        return {**rec, "error": "unexpected_prompt_frame"}
    if sample_dir is not None:
        try:
            from triage.sample_match import restore

            comparison = restore(sample_dir, data)
        except Exception:  # noqa: BLE001 - optional reporting must not invalidate an already paid run
            comparison = {"reason": "unavailable"}
        if "reason" in comparison:
            warning = "sample summary unavailable"
            if "matrix" in comparison:
                warning = "sample counts saved, visible log overlap unknown"
            print(f"{sc_id} {warning}. Investigation result preserved.", file=sys.stderr)
    if rec["total_tokens"] is None or data.get("usage_incomplete"):
        rec["usage_incomplete"] = True
    if data.get("log_window_mode") != (log_precision.MODE if log_window_ms else None):
        return {**rec, "error": "unexpected_log_window_mode"}
    if log_window_ms:
        rec["log_window_mode"] = log_precision.MODE
    if data.get("log_feedback_mode") != feedback_mode:
        return {**rec, "error": "unexpected_log_feedback_mode"}
    if log_feedback:
        rec["log_feedback_mode"] = feedback_mode
    exposures = {}
    for _, policy in _COUNTED.values():
        error, count = policy.check(data, modes.get(policy.MODE))
        if error:
            return {**rec, "error": error}
        if count is not None:
            exposures[policy.COUNT] = count
    if data.get("log_assertion_mode") != assertion_mode:
        return {**rec, "error": "unexpected_log_assertion_mode"}
    if log_assertions:
        if data.get("prompt_version") != "v4":
            return {**rec, "error": "unexpected_prompt_version"}
        rec["log_assertion_mode"] = assertion_mode
    if issue := _route_problem(data, route_mode):
        return {**rec, "error": issue}
    if clock_basis and not _matches_monitor(data, clock_basis):
        return {**rec, "error": "unexpected_observation"}
    if not v4_inputs.matches(data, v4_input_sha256):
        return {**rec, "error": "unexpected_v4_inputs"}
    if v4_input_sha256 is not None:
        rec[v4_inputs.RECEIPT] = v4_input_sha256
    if route_mode:
        rec.update(route_count_mode=route_mode, route_counts_available=data["route_counts"] is not None)
    rec.update(exposures)
    if bare:
        rec[prompt_frame.RECEIPT] = bare
    rec["finish_reason"] = data.get("finish_reason")
    rec["tool_calls"] = len(data.get("tool_calls") or [])
    # which skills (SOP documents) the agent chose to read
    rec["skills_fetched"] = [str(t.get("description") or "") for t in data.get("tool_calls") or []
                             if t.get("tool_name") == "fetch_skill"]
    rec["answer"] = data.get("result") or ""
    rec["answer_sha256"] = answer_digest
    rec["frame"], rec["before"], rec["metrics"] = data.get("frame"), data.get("before"), data.get("metrics")
    rec["prompt_version"] = data.get("prompt_version")
    rec["metrics_calls"] = sum(1 for t in data.get("tool_calls") or [] if t.get("tool_name") == "boutique_pod_metrics")
    # A paid, completed investigation stays completed even when its report is not usable.
    report, structure = holmes_io.diagnosis_block(rec["answer"])
    claims = (report or {}).get("root_causes")
    if report is not None and (not isinstance(claims, list) or any(
        not isinstance(c, dict) or any(not isinstance(c.get(key), str) or not c[key].strip()
                                       for key in ("object", "cause")) for c in claims
    )):
        structure = "invalid_claims"
    rec["report_status"] = structure
    rec["root_causes"] = claims if structure == "complete" else None
    return rec


def _usage_lines(runs, journal):
    lines = ["", "## Token usage", ""]
    if journal is None:
        receipts, legacy = [], runs
        lines.append("Index only. Start history and the shared cap are unknown.")
    else:
        try:
            limit, receipts, legacy = journal.usage_snapshot(runs)
        except (KeyError, OSError, RecursionError, TypeError, ValueError, SystemExit):
            return lines + ["Usage unavailable. Check the journal, shard indexes and provider statement."]
        ready = sum(r["state"] == "ready" for r in receipts)
        reserved = ready + sum(r["state"] == "reserved" for r in receipts)
        cap = limit if limit is not None else "none"
        lines += ["| Starts across all shards | Shared cap | Reserved | Verified ready within reserved |",
                  "| ---: | ---: | ---: | ---: |", f"| {len(receipts) + len(legacy)} | {cap} | {reserved} | {ready} |", ""]
    if legacy:
        lines.append(f"Historical rows included — {len(legacy)}. Earlier attempts may be missing.")
    if not receipts and not legacy:
        return lines + ["No recorded usage. Check the provider statement for charges."]

    groups = {"Successful": [], "Failed": [], "Unresolved": []}
    labels = {"success": "Successful", "ready": "Successful", "failed": "Failed", "reserved": "Unresolved"}
    for receipt in receipts:
        groups[labels[receipt["state"]]].append(receipt)
    for row in legacy:
        groups["Failed" if row.get("error") else "Successful"].append(row)
    lines += ["", "| Attempts | Count | Known token subtotal | Missing | Partial |",
              "| --- | ---: | ---: | ---: | ---: |"]
    groups["All"] = receipts + legacy
    for label, rows in groups.items():
        known = [r for r in rows if "total_tokens" in holmes_io.usage(r)]
        partial = sum(1 for r in known if r.get("usage_incomplete") or r.get("error")
                      or r.get("state") in ("failed", "reserved"))
        subtotal = sum(r["total_tokens"] for r in known) if known else ("unknown" if rows else "-")
        lines.append(f"| {label} | {len(rows)} | {subtotal} | {len(rows) - len(known)} | {partial} |")
    stages = [record[pilot_status.FIELD] for record in receipts if pilot_status.FIELD in record]
    if stages:
        lines += ["", "| Recorded environment failures | Attempts |", "| --- | ---: |"]
        lines += [f"| {stage} | {stages.count(stage)} |" for stage in pilot_status.CODES if stage in stages]
        lines += ["", "Counts include failed attempts before a retry. Older records without a stage are omitted."]
    return lines + ["", ("Verified ready results count as successful. Subtotals include recorded failures "
                         "before retries and partial counters. Missing counters are excluded. "
                         "Check provider records for actual charges.")]


def _coverage(runs, journal):
    """Count distinct indexed successes against the shared plan."""
    if journal is None:
        return "Plan coverage unknown without a registered repeat target."
    try:
        config = holmes_io.read_response(journal.manifest)
        repeats = config.get("planned_repeats")
        ids = set(config["plan"]["ids"])
        if type(repeats) is not int or repeats < 1 or not ids:
            return "Plan coverage unknown without a registered repeat target."
        jobs = {(r["scenario"], r["repeat"]) for r in runs if not r.get("error")}
        if any(sid not in ids or type(rep) is not int or not 1 <= rep <= repeats for sid, rep in jobs):
            return "Plan coverage unavailable. Check indexed jobs against the saved plan."
    except (KeyError, TypeError, ValueError, OSError, RecursionError):
        return "Plan coverage unavailable. Check the batch journal."
    text = f"The index contains successes for {len(jobs)}/{len(ids) * repeats} planned runs across all shards."
    if config.get("prior_plan_unknown") or config.get("legacy"):
        text += " The original repeat target is unknown. The plan shown is a lower bound."
    return text


def summarise(runs: list[dict], scenarios: dict, *, journal=None) -> str:
    def fmt(xs):
        return f"{statistics.mean(xs):.0f} / {min(xs)}-{max(xs)}" if xs else "-"

    def counters(rows, key):
        xs = [r[key] for r in rows if key in holmes_io.usage(r)
              and not (key == "total_tokens" and r.get("usage_incomplete"))]
        coverage = f" ({len(xs)}/{len(rows)} used)" if len(xs) < len(rows) else ""
        return fmt(xs) + coverage

    lines = ["# HolmesGPT batch summary", "",
             "Grading is provisional (keyword match on the free-text answer); read the answers before trusting it.", "",
             "| scenario | runs | auto_correct | names noise | tokens (mean / min-max) | model calls | tool calls | wall s |",
             "| --- | --- | --- | --- | --- | --- | --- | --- |"]
    for sc_id in scenarios:
        rs = [r for r in runs if r["scenario"] == sc_id]
        ok = [r for r in rs if not r.get("error")]
        if not rs:
            continue
        correct = sum(1 for r in ok if r["grade"]["auto_correct"])
        named = sum(1 for r in ok if r["grade"].get("noise_named"))
        tools = [r["tool_calls"] for r in ok]
        walls = [r["wall_s"] for r in ok]
        lines.append(f"| {sc_id} | {len(rs)} ({len(rs) - len(ok)} failed) | {correct}/{len(ok)} | {named}/{len(ok)} | "
                     f"{counters(ok, 'total_tokens')} | {counters(ok, 'num_llm_calls')} | {fmt(tools)} | {fmt(walls)} |")
    ok_all = [r for r in runs if not r.get("error")]
    total = sum(1 for r in ok_all if r["grade"]["auto_correct"])
    lines += ["", f"Runs: {len(ok_all)} finished, {len(runs) - len(ok_all)} failed. Auto-grade (keyword match, needs a human read): {total}/{len(ok_all)} correct.",
              _coverage(runs, journal),
              "A scenario is stable when all its runs agree (all correct or all wrong)."]
    if any(prompt_frame.expected(r.get("frame"), r.get("prompt_version")) and prompt_frame.RECEIPT not in r
           for r in ok_all):
        lines.append("Historical V3/V4 frame=none did not remove the production preface. "
                     "Do not use these results as a bare-prompt control.")
    counted = [r for r in ok_all if "route_count_mode" in r]
    if counted:
        from triage import route_prompt

        available = sum(r.get("route_counts_available") is True for r in counted)
        compact = all(r["route_count_mode"] == route_prompt.COMPACT_MODE for r in counted)
        label = "Slow checkout counts" if compact else "Route counts"
        lines.append(f"{label} were available for {available}/{len(counted)} completed investigations.")
    for label, policy in _COUNTED.values():
        versions = coach_experiment.feedback.MODES if policy is coach_experiment else (policy.feedback.MODE,)
        for version in versions:
            counts = [r[policy.COUNT] for r in ok_all if r.get(policy.MODE) == version]
            if not counts:
                continue
            group = f"{label} ({version})" if policy is coach_experiment else label
            lines.append(f"{group} feedback was enabled on {len(counts)} completed investigations. "
                         f"{sum(n > 0 for n in counts)} recorded at least one verified hint, "
                         f"with {sum(counts)} hints overall.")
    return "\n".join(lines + _usage_lines(runs, journal)) + "\n"


def main() -> int:
    ap = argparse.ArgumentParser(allow_abbrev=False)
    ap.add_argument("--split", default="dev", choices=["dev", "holdout", "all"])
    ap.add_argument("--scenarios", help="comma-separated ids; omit for all scenarios in --split")
    ap.add_argument("--repeats", type=int, default=3)
    ap.add_argument("--max-steps", type=int, default=25)
    ap.add_argument("--noise", default="none", help="none, random by application, or comma-separated compatible ids from scenarios/noise.yaml")
    ap.add_argument("--skills", default="", help="comma-separated skill directories relative to the repo; empty = no SOP")
    ap.add_argument("--source", default="handwritten", choices=["handwritten", "generated", "all"])
    ap.add_argument("--frame", default="prod", choices=["prod", "none"])
    ap.add_argument("--metrics", action="store_true", help="give the agent the boutique_pod_metrics tool")
    ap.add_argument("--tag")
    ap.add_argument("--prompt", default="auto", choices=["auto", "v2", "v3", "v4"], help="see holmes_pilot.py --prompt")
    ap.add_argument("--finalize", action="store_true", help="required to run holdout scenarios and the third bank's test scenarios")
    ap.add_argument("--shard", default="1/1", help="k/n: run only this cluster's share of the plan (see the module docstring)")
    ap.add_argument("--log-window-ms", action="store_true", help="opt in to the absolute-time log experiment")
    feedback = ap.add_mutually_exclusive_group()
    feedback.add_argument("--log-feedback", action="store_true", help="opt in to hints for invalid log arguments")
    feedback.add_argument("--endpoint-feedback", action="store_true", help="opt in to EndpointSlice hints on V4 learning runs")
    feedback.add_argument("--cart-feedback", action="store_true", help="opt in to cart log hints on V4 learning runs")
    feedback.add_argument("--coach-feedback", action="store_const", const=coach_experiment.feedback.MODE,
                          help="opt in to tool error hints on V4 learning runs")
    feedback.add_argument("--coach-feedback-v2", dest="coach_feedback", action="store_const",
                          const=coach_experiment.feedback.ARGUMENT_MODE, help="also flag unquoted query values")
    ap.add_argument("--log-assertions", action="store_true", help="request visible-log assertions for V4 learning only")
    counts_group = ap.add_mutually_exclusive_group()
    counts_group.add_argument("--route-counts", action="store_true", help="include frontend route counts for V4 learning only")
    counts_group.add_argument("--slow-checkout-count", action="store_true",
                              help="include only the count of checkouts taking at least 180 ms for V4 learning")
    ap.add_argument("--sample-dir", type=Path, help="save separate local Boutique sample summaries after reset")
    ap.add_argument("--max-starts", type=int, help="shared cap on pilot starts including failed attempts")
    ap.add_argument("--retry-failed", action="store_true", help="allow a new attempt after checking usage and cluster reset")
    ap.add_argument("--accept-legacy", action="store_true", help="register previously unjournaled results after manual review")
    args = ap.parse_args()
    if args.log_window_ms and args.accept_legacy:
        ap.error("the log window experiment requires a new tag")
    if args.log_feedback and args.accept_legacy:
        ap.error("the log feedback experiment requires a new tag")
    for key, (label, _) in _COUNTED.items():
        if getattr(args, key) and args.accept_legacy:
            ap.error(f"the {label} feedback experiment requires a new tag")
    if args.log_assertions and args.accept_legacy:
        ap.error("the log assertion experiment requires a new tag")
    if (args.route_counts or args.slow_checkout_count) and args.accept_legacy:
        ap.error("the route count experiment requires a new tag")
    if args.tag is None:
        if args.retry_failed or args.accept_legacy:
            ap.error("retry or legacy adoption requires an explicit --tag")
        args.tag = time.strftime("%Y%m%d-%H%M%S")
    if args.repeats < 1 or args.max_steps < 1 or (args.max_starts is not None and args.max_starts < 1):
        ap.error("repeats, steps and optional start cap must be positive")
    if not re.fullmatch(r"[\w-][\w.+-]*", args.tag):
        ap.error("tag must be a single directory name")
    shard, shards = parse_shard(args.shard)
    cluster = os.environ.get("ADMIN_CONTEXT", "").removeprefix("kind-")

    catalog = load_scenarios(split="all", source="all")
    if args.scenarios is None:
        pool = catalog if args.source == "all" else load_scenarios(split="all", source=args.source)
        in_source = {s["id"] for s in pool}
        ids = [s["id"] for s in catalog if s["id"] in in_source
               and (args.split == "all" or s.get("split") == args.split)]
    else:
        ids = args.scenarios.split(",")
    try:
        all_sc = scenario_selection.select(catalog, ids)
    except ValueError as error:
        ap.error(str(error))
    if args.coach_feedback:
        from scripts.holmes_pilot import require_coach_feedback

        if args.coach_feedback not in coach_experiment.feedback.MODES:
            ap.error("unsupported coach feedback version")
        for sid in ids:
            require_coach_feedback(all_sc[sid], args.prompt, _pilot_flag("coach_feedback", args.coach_feedback))
    if args.cart_feedback:
        from scripts.holmes_pilot import require_cart_feedback

        for sid in ids:
            require_cart_feedback(all_sc[sid], args.prompt)
    if args.endpoint_feedback:
        from scripts.holmes_pilot import require_endpoint_feedback

        for sid in ids:
            require_endpoint_feedback(all_sc[sid], args.prompt)
    if args.log_assertions:
        from scripts.holmes_pilot import require_log_assertions

        for sid in ids:
            require_log_assertions(all_sc[sid], args.prompt)
    if args.route_counts or args.slow_checkout_count:
        from scripts.holmes_pilot import require_route_counts

        for sid in ids:
            require_route_counts(all_sc[sid], args.prompt, compact=args.slow_checkout_count)
    holdout = [i for i in ids if all_sc[i].get("split") == "holdout"]
    if holdout and not args.finalize:
        sys.exit(f"refusing holdout scenarios {holdout} without --finalize (keeps the held-out set clean)")
    test_v3 = [i for i in ids if int(all_sc[i].get("bank") or 0) >= 3 and all_sc[i].get("pool") == "test"]
    if test_v3 and not args.finalize:
        sys.exit(f"refusing the third bank's test scenarios {test_v3} without --finalize (not run until the method is fixed)")

    out_dir = REPO / "results" / "holmes_batch" / args.tag
    if args.retry_failed and not Journal(out_dir).manifest.is_file():
        ap.error("--retry-failed requires an existing journaled tag")
    out_dir.mkdir(parents=True, exist_ok=True)
    plan = [(sc_id, rep) for rep in range(1, args.repeats + 1) for sc_id in ids]  # round-robin: repeat 1 of all, then 2...
    if out_dir.is_symlink():
        ap.error("expected a regular batch directory")
    journal = Journal(out_dir)
    with journal.exclusive(shard):
        return dispatch(args, all_sc, ids, plan, shard, shards, cluster, out_dir, journal)


def dispatch(args, all_sc, ids, plan, shard, shards, cluster, out_dir, journal):
    sharded = shards > 1
    merged = out_dir / "runs.jsonl"
    runs_file = out_dir / f"runs-shard{shard}of{shards}.jsonl" if sharded else merged
    mine = {(s, r) for s, r in plan if shard_of(ids, s, r, shards) == shard}
    model = experiment_identity.model_name(REPO)
    if not model.strip():
        sys.exit("empty pilot model identifier")
    pilot_options = {"model": model, "log_window_ms": args.log_window_ms}
    feedback_mode = _feedback_mode(getattr(args, "log_feedback", False))
    if feedback_mode:
        pilot_options["log_feedback"] = True
    for key in _COUNTED:
        if value := getattr(args, key, None):
            pilot_options[key] = value
    modes = _modes(pilot_options)
    assertion_mode = _assertion_mode(getattr(args, "log_assertions", False))
    if assertion_mode:
        pilot_options["log_assertions"] = True
    compact = getattr(args, "slow_checkout_count", False)
    route_mode = _route_count_mode(getattr(args, "route_counts", False), compact)
    if route_mode:
        pilot_options["slow_checkout_count" if compact else "route_counts"] = True
    if getattr(args, "sample_dir", None) is not None:
        pilot_options["sample_dir"] = args.sample_dir
    fingerprints = experiment_identity.identity(REPO, args.skills, model)
    with journal.publishing():
        files = shard_files(out_dir)
        if not sharded and files:
            sys.exit("continue the sharded batch with the same shard count")
        if sharded and merged.exists() and not files:
            sys.exit("cannot shard an unsharded batch")
        existing = []
        seen = set()
        for path in files if sharded else [merged]:
            if sharded and not path.name.endswith(f"of{shards}.jsonl"):
                sys.exit("conflicting shard counts")
            for row in read_runs(path):
                key = (row["scenario"], row["repeat"])
                if key in seen or key not in plan:
                    sys.exit("duplicate or unplanned result in batch")
                if sharded and path.name != f"runs-shard{shard_of(ids, *key, shards)}of{shards}.jsonl":
                    sys.exit("result belongs to another shard")
                existing.append(row)
                seen.add(key)
        # A staged answer may be absent from the index. Reject a shorter
        # invocation that cannot publish it before changing any shared limits.
        pending = journal.directory / f"ready-{shard}.json"
        if pending.is_file():
            row = holmes_io.read_response(pending).get("row")
            if (not isinstance(row, dict) or not isinstance(row.get("scenario"), str)
                    or type(row.get("repeat")) is not int or (row["scenario"], row["repeat"]) not in mine):
                sys.exit("restore the original repeat count to include the pending result")
            _check_route_index(row, route_mode)
        bare_versions = prompt_frame.selected(args.frame, args.prompt, ids, all_sc)
        old_plan = holmes_io.read_response(journal.manifest).get("plan") if journal.manifest.is_file() else None
        old_bare = bool(bare_versions) and (
            (isinstance(old_plan, dict) and prompt_frame.PLAN not in old_plan)
            or (not journal.manifest.exists() and bool(existing))
        )
        versions = {} if old_bare else bare_versions
        inputs = v4_batch.prepare(REPO, ids, all_sc, args.noise, load_noises, old_plan, bool(existing))
        staged_rows = []
        for staged in journal.directory.glob("ready-*.json"):
            staged_row = holmes_io.read_response(staged).get("row")
            if isinstance(staged_row, dict):
                staged_rows.append(staged_row)
                for _, policy in _COUNTED.values():
                    policy.check_index(staged_row, modes.get(policy.MODE))
                if journal.manifest.is_file():
                    config = holmes_io.read_response(journal.manifest)
                    _, _, answer, _ = journal._publication(staged, existing, config)
                    saved = holmes_io.read_response(answer)
                    if not prompt_frame.matches(saved, versions.get(staged_row["scenario"])):
                        sys.exit("inconsistent pending bare prompt. Restore the original batch")
                    if not v4_inputs.matches(saved, staged_row.get(v4_inputs.RECEIPT)):
                        sys.exit("inconsistent pending V4 inputs. Restore the original batch")
                    for label, policy in _COUNTED.values():
                        error, count = policy.check(saved, modes.get(policy.MODE))
                        if error or count != staged_row.get(policy.COUNT):
                            sys.exit(f"pending {label} feedback does not match the staged result")
        # The CLI settings and scenario order determine which worker owns each run.
        settings = {k: getattr(args, k) for k in ("frame","metrics","skills","prompt","max_steps","noise")}
        settings.update(ids=ids, shards=shards, **fingerprints,
                        log_window_mode=log_precision.MODE if args.log_window_ms else "upstream")
        settings.update(monitor_plan(ids, all_sc))
        if inputs.binding is not None:
            settings[v4_inputs.PLAN] = inputs.binding
        try:
            for row in existing + staged_rows:
                v4_inputs.check_row(inputs.binding, args.noise, row)
        except (KeyError, TypeError, ValueError):
            sys.exit("inconsistent V4 input receipt. Restore the original batch")
        noise_revision, draws, keywords = _noise_draws(
            args.noise, plan, all_sc, journal, existing, staged_rows, inputs
        )
        if versions:
            settings[prompt_frame.PLAN] = versions
        if any(not prompt_frame.check_row(row, versions) for row in existing + staged_rows):
            sys.exit("inconsistent bare prompt version. Restore the original batch")
        settings.update(noise_revision)
        # Omit the key entirely for ordinary and window-only plans created before this experiment.
        if feedback_mode:
            if existing and not journal.manifest.exists():
                sys.exit("the log feedback experiment requires a new tag, not historical results")
            settings["log_feedback_mode"] = feedback_mode
        for label, policy in _COUNTED.values():
            if policy.MODE in modes and existing and not journal.manifest.exists():
                sys.exit(f"the {label} feedback experiment requires a new tag")
        settings.update(modes)
        if assertion_mode:
            if existing and not journal.manifest.exists():
                sys.exit("the log assertion experiment requires a new tag, not historical results")
            settings["log_assertion_mode"] = assertion_mode
        if route_mode:
            if existing and not journal.manifest.exists():
                sys.exit("the route count experiment requires a new tag, not historical results")
            settings["route_count_mode"] = route_mode
        for row in existing:
            for _, policy in _COUNTED.values():
                policy.check_index(row, modes.get(policy.MODE))
            _check_route_index(row, route_mode)
            if args.accept_legacy and not row.get("error") and not journal.manifest.exists():
                _check_adoption(journal, row, all_sc[row["scenario"]])
        # Restore already-paid staged answers, but never mix new bare prompts into a historical
        # plan which used a production preface for the same --frame none setting.
        blocked = None in draws.values() or old_bare or bool(inputs.blocked)
        reason = ("historical frame=none used a production preface. Choose a new tag" if old_bare
                  else inputs.blocked or "original noise draw is incompatible with Boutique. Choose a new tag")
        if blocked and args.accept_legacy:
            sys.exit(reason)
        if not journal.configure(settings, existing, None if blocked else args.max_starts,
                                 accept_legacy=args.accept_legacy,
                                 planned_repeats=None if blocked else args.repeats,
                                 retry_jobs=mine if args.retry_failed else None):
            print("Historical summary only. Legacy results have not been verified.")
            print(summarise(existing, ids))
            if mine - {(row["scenario"], row["repeat"]) for row in existing if not row.get("error")}:
                sys.exit(reason if blocked else "review historical results before resuming with --accept-legacy")
            return 0
        runs = journal.publish(shard, mine, read_runs(runs_file), runs_file)
        done = {(r["scenario"], r["repeat"]) for r in existing + runs if not r.get("error")}
        if sharded and (files or runs):
            merge_shards(out_dir, ids, plan, journal=journal)
        else:
            write_atomic(out_dir / "summary.md", summarise(runs, ids, journal=journal))
    if blocked:
        if (old_bare or inputs.blocked) and not (set(plan) - done):
            print(reason, file=sys.stderr)
            return 0
        sys.exit(reason)
    print(f"{len(plan)} runs planned"
          + (f", {len(mine)} of them on this shard ({shard}/{shards}, cluster {cluster or '?'})" if shards > 1 else "")
          + f", {len(done)} already done in {out_dir.relative_to(REPO)}", flush=True)
    for n, (sc_id, rep) in enumerate(plan, 1):
        if (sc_id, rep) in done or (sc_id, rep) not in mine:
            continue
        print(f"[{n}/{len(plan)}] {sc_id} repeat {rep} ...", flush=True)
        noise_ids = draws[sc_id, rep]
        print(f"    noise: {noise_ids or 'none'}", flush=True)
        key = sc_id, rep
        prior = next((r for r in runs if (r["scenario"], r["repeat"]) == key), None)
        target = out_dir / f"{sc_id}-r{rep}.json"
        if target.exists() or target.is_symlink():
            sys.exit("unaccounted answer file; inspect it before another paid run")
        if experiment_identity.identity(REPO, args.skills, model) != fingerprints:
            sys.exit("custom skills changed during the batch; review before continuing")
        inputs.before_start(REPO, ids, args.noise, load_scenarios, load_noises)
        input_digest = v4_inputs.job(inputs.binding, sc_id, noise_ids)
        with journal.publishing():
            ticket = journal.reserve(key, cluster, args.retry_failed, previously_failed=prior is not None)
            # Preserve the reservation even if this pilot never writes a result.
            current = _shard_rows(out_dir, plan) if sharded else runs
            write_atomic(out_dir / "summary.md", summarise(current, ids, journal=journal))
        # Failed and interrupted artifacts stay outside the public set of successful answers.
        attempt = journal.directory / "attempts" / ticket / target.name
        attempt.parent.mkdir(parents=True)
        extra = {"bare_version": versions[sc_id]} if sc_id in versions else {}
        if input_digest is not None:
            extra["v4_input_sha256"] = input_digest
        rec = run_one(sc_id, attempt, args.max_steps, noise_ids, args.skills, args.frame, args.metrics,
                      args.prompt, allow_test=args.finalize, clock_basis=expected_clock(all_sc[sc_id]),
                      **extra, **pilot_options)
        if not rec.get("error") and (attempt.is_symlink() or not attempt.is_file()):
            rec["error"] = "missing_artifact"
            rec.pop("answer_sha256", None)
            rec.pop(prompt_frame.RECEIPT, None)
            rec.pop(v4_inputs.RECEIPT, None)
            for _, policy in _COUNTED.values():
                rec.pop(policy.COUNT, None)
        rec.update(repeat=rep, cluster=cluster, dispatch=ticket, **noise_revision)
        if noise_revision:
            rec.setdefault("noise", noise_ids)
        if sharded:
            rec["shard"] = f"{shard}/{shards}"
        rec["grade"] = None if rec.get("error") else grade(
            rec.get("answer", ""), all_sc[sc_id]["answer"], noise_ids, keywords[key]
        )
        rec.pop("answer", None)
        with journal.publishing():
            if not rec.get("error"):
                rec["answer_file"] = str(target.relative_to(REPO))
                journal.stage(shard, rec, attempt)
                runs = journal.publish(shard, mine, runs, runs_file)
            else:
                runs = [r for r in runs if (r["scenario"], r["repeat"]) != key] + [rec]
                write_atomic(runs_file, "".join(json.dumps(r, ensure_ascii=False) + "\n" for r in runs))
                journal.finish(ticket, rec)
            if sharded:
                merge_shards(out_dir, ids, plan, journal=journal)
            else:
                write_atomic(out_dir / "summary.md", summarise(runs, ids, journal=journal))
        status = "ERROR" if rec.get("error") else ("ok" if rec["grade"]["auto_correct"] else "WRONG?")
        print(f"    skills read: {rec.get('skills_fetched')}", flush=True)
        print(f"    {status}  {rec.get('total_tokens')} tokens, {rec.get('num_llm_calls')} model calls, "
              f"{rec['wall_s']} s", flush=True)
        if rec.get("error"):
            print("Batch stopped. Check cluster state, saved response and usage before resuming.", file=sys.stderr)
            return 1
    summary = out_dir / "summary.md"
    print(summary.read_text(encoding="utf-8") if summary.exists() else "no runs recorded yet")
    return 0


if __name__ == "__main__":
    sys.exit(main())
