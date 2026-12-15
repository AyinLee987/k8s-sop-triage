"""Admission check: try a library's experience entries on the validation scenarios, each run with a random half of them.

  python scripts/admission.py run --lib holmes/skills/xinc-D-cand --scenarios CV01,CV02 --repeats 10 --tag adm-D --metrics
  python scripts/admission.py effects --tag adm-D --grades <file.json>     # after the runs were graded by hand
  python scripts/admission.py build --lib holmes/skills/xinc-D-cand --drop boutique-triage-overview:E9 --out holmes/skills/xinc-D-adm

Why halves instead of "the whole library, with and without": a library that is only accepted or rejected as a whole
gives the same library as "used as written" whenever it passes, and says nothing about which entry did the damage.
With a random half per run every entry is present in half of the runs and absent in the other half, so one batch of
runs gives each entry an estimate: pass rate with it minus pass rate without it (docs/RESEARCH-admission.md, ASSAY).

The halves are balanced inside each scenario: repeats come in pairs, the second run of a pair gets exactly the entries
the first one did not. So an entry is present in half of every scenario's runs and a hard scenario cannot make an entry
look bad. The halves depend only on (seed, library name, scenario, pair), so a rerun uses the same ones.

Only validation scenarios (pool: val) are accepted. Grading is by hand (boutique/eval_grades_v2.json); this program
never decides whether a run passed.
"""
from __future__ import annotations

import argparse
import json
import os
import random
import re
import shutil
import sys
import tempfile
import time
from hashlib import sha256
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO))
sys.path.insert(0, str(REPO / "scripts"))
sys.path.insert(0, str(REPO / "boutique"))

import reflect  # noqa: E402  (boutique/reflect.py: the entry section's format)


from triage import experiment_identity, traffic_scope
from triage.batch_journal import Journal
from triage.holmes_io import parse_object, read_response, write_atomic


def entries(lib: Path) -> list[str]:
    """Every entry of the library as "<sop>:<id>", in a fixed order."""
    out = []
    for p in sorted(lib.glob("*/SKILL.md")):
        _, body = reflect.split(p.read_text(encoding="utf-8"))
        out += [f"{p.parent.name}:{i}" for i, _, _ in reflect.items_of(body)]
    return out


def halves(keys: list[str], seed: str, lib_name: str, sid: str, rep: int) -> list[str]:
    """The entries present in repeat `rep` (1-based). Repeats 2k+1 and 2k+2 are complements of each other."""
    pair = (rep - 1) // 2
    order = sorted(keys)
    random.Random(f"{seed}|{lib_name}|{sid}|{pair}").shuffle(order)
    first = set(order[: (len(order) + (pair % 2)) // 2])   # odd counts: alternate which half gets the extra entry
    return sorted(first if rep % 2 else set(keys) - first)


def write_subset(lib: Path, keep: set[str], out: Path) -> None:
    """A copy of the library with only the entries in `keep`; everything else in the SOPs is unchanged."""
    if lib.resolve() in out.resolve().parents or out.is_symlink() or out.exists():
        sys.exit("expected a fresh output directory outside the source library")
    shutil.copytree(lib, out)
    for p in sorted(out.glob("*/SKILL.md")):
        head, body = reflect.split(p.read_text(encoding="utf-8"))
        items = reflect.items_of(body)
        kept = [it for it in items if f"{p.parent.name}:{it[0]}" in keep]
        if len(kept) != len(items):
            p.write_text(f"---\n{head}---\n\n{reflect.with_items(body, kept)}\n", encoding="utf-8")


def _tree_digest(folder: Path) -> str:
    """Bind the plan to content as well as stable entry IDs and library name."""
    hashes = {}
    for path in sorted(folder.rglob("*")):
        if path.is_symlink() or getattr(path, "is_junction", lambda: False)():
            sys.exit("expected a self-contained skill library")
        if path.is_file():
            hashes[path.relative_to(folder).as_posix()] = sha256(path.read_bytes()).hexdigest()
    return sha256(json.dumps(hashes, sort_keys=True).encode()).hexdigest()


def _index(path: Path) -> list[dict]:
    if path.is_symlink():
        sys.exit("unexpected index link")
    if not path.exists():
        return []
    rows = [parse_object(line) for line in path.read_bytes().splitlines() if line.strip()]
    keys = set()
    for row in rows:
        key = row.get("scenario"), row.get("repeat")
        if not isinstance(key[0], str) or type(key[1]) is not int or key[1] < 1 or key in keys:
            sys.exit("unexpected or duplicate admission result")
        keys.add(key)
    return rows


def cmd_run(args) -> int:
    import holmes_batch
    from triage.lifecycle import load_scenarios

    if args.max_steps < 1 or args.repeats < 1 or (args.max_starts is not None and args.max_starts < 1):
        sys.exit("repeats, steps and optional start cap must be positive")
    known = {s["id"]: s for s in load_scenarios(split="all", source="all")}
    ids = args.scenarios.split(",")
    if not all(i and i in known and re.fullmatch(r"[\w-]+", i) for i in ids) or len(ids) != len(set(ids)):
        sys.exit("expected distinct known scenarios")
    if any(known[i].get("pool") != "val" or known[i].get("split") == "holdout" for i in ids):
        sys.exit("the admission check only runs on validation scenarios (pool: val)")
    lib = (REPO / args.lib).resolve()
    out_dir = REPO / "results" / "admission" / args.tag
    if not lib.is_dir() or out_dir.resolve().is_relative_to(lib) or out_dir.is_symlink():
        sys.exit("invalid library or output directory")
    model = experiment_identity.model_name(REPO)
    if not model.strip():
        sys.exit("empty pilot model identifier")
    journal = Journal(out_dir, family="admission")
    if args.retry_failed and not journal.manifest.is_file():
        sys.exit("--retry-failed requires an existing journaled tag")
    # One writer per tag. Use an immutable private copy so edits to the source between
    # paid calls cannot change the complementary half of an experiment.
    with journal.exclusive(1), tempfile.TemporaryDirectory(dir=out_dir, prefix=".skills-") as tmp:
        signature = _tree_digest(lib)
        source = Path(tmp) / "source"
        shutil.copytree(lib, source)
        if _tree_digest(source) != signature:
            sys.exit("skill library changed while preparing admission")
        keys = entries(source)
        if not keys or len(set(keys)) != len(keys):
            sys.exit("expected distinct experience entries")
        settings = {
            "model_sha256": sha256(model.encode()).hexdigest(),
            "library_sha256": signature, "lib": args.lib, "ids": ids, "seed": args.seed,
            "max_steps": args.max_steps, "metrics": args.metrics, "entries": keys,
        }
        if any(known[sid].get("app") == "boutique" for sid in ids):
            settings.update(
                traffic_scope=traffic_scope.CURRENT,
                summary_revision=traffic_scope.SUMMARY_REVISION,
                observation_revision=traffic_scope.OBSERVATION_REVISION,
            )
        plan = [(sid, rep) for rep in range(1, args.repeats + 1) for sid in ids]
        jobs = set(plan)
        runs_file = out_dir / "runs.jsonl"
        runs = _index(runs_file)
        if any((r["scenario"], r["repeat"]) not in jobs for r in runs):
            sys.exit("existing results outside admission plan")
        if not journal.configure(settings, runs, args.max_starts, retry_jobs=jobs if args.retry_failed else None):
            sys.exit("legacy admission history cannot be verified; inspect it before starting a new batch")
        runs = journal.publish(1, jobs, runs, runs_file)
        done = {(r["scenario"], r["repeat"]) for r in runs if not r.get("error")}
        expected = {f"{sid}-r{rep}.json" for sid, rep in done}
        if any(path.name not in expected for path in out_dir.glob("*-r*.json")):
            sys.exit("unaccounted admission answer; inspect it before another paid run")
        cluster = os.environ.get("ADMIN_CONTEXT", "").removeprefix("kind-")
        print(f"{len(plan)} runs planned, {len(done)} already done; {len(keys)} entries in {args.lib}", flush=True)
        for n, (sid, rep) in enumerate(plan, 1):
            key = (sid, rep)
            if key in done:
                continue
            present = halves(keys, args.seed, lib.name, sid, rep)
            target = out_dir / f"{sid}-r{rep}.json"
            if target.is_symlink() or target.exists():
                sys.exit("unexpected admission destination")
            prior = any((r["scenario"], r["repeat"]) == key for r in runs)
            print(f"[{n}/{len(plan)}] {sid} repeat {rep}: {len(present)}/{len(keys)} entries ...", flush=True)
            with tempfile.TemporaryDirectory(dir=tmp) as job:
                subset = Path(job) / "library"
                write_subset(source, set(present), subset)
                if sorted(entries(subset)) != present:
                    sys.exit("unexpected admission subset")
                ticket = journal.reserve(key, cluster, args.retry_failed, previously_failed=prior)
                attempt = journal.directory / "attempts" / ticket / target.name
                attempt.parent.mkdir(parents=True)
                rec = holmes_batch.run_one(
                    sid, attempt, args.max_steps, [], str(subset.relative_to(REPO)), "prod", args.metrics, model=model
                )
            rec.update(repeat=rep, lib=args.lib, entries_present=present, entries_all=keys,
                       seed=args.seed, cluster=cluster, dispatch=ticket)
            rec.pop("answer", None)
            if not rec.get("error") and (not attempt.is_file() or attempt.is_symlink()):
                rec["error"] = "missing_artifact"
            if rec.get("error"):
                runs = [r for r in runs if (r["scenario"], r["repeat"]) != key] + [rec]
                write_atomic(runs_file, "".join(json.dumps(r, ensure_ascii=False) + "\n" for r in runs))
                journal.finish(ticket, rec)
                print("Admission stopped. Verify usage, reset and saved responses before resuming.", file=sys.stderr)
                return 1
            rec["answer_file"] = str(target.relative_to(REPO))
            journal.stage(1, rec, attempt)
            runs = journal.publish(1, jobs, runs, runs_file)
            print(f"    ok  {rec.get('total_tokens')} tokens, {rec.get('num_llm_calls')} model calls, {rec['wall_s']} s", flush=True)
    return 0


def effects(runs: list[dict], passed: dict[tuple[str, int], bool]) -> list[dict]:
    """Per entry: pass rate of the runs that had it minus pass rate of the runs that did not, averaged over scenarios
    (each scenario counts the same, so its difficulty cancels). Runs without a grade are left out."""
    keys = runs[0]["entries_all"]
    by_sc: dict[str, list[dict]] = {}
    for r in runs:
        if (r["scenario"], r["repeat"]) in passed:
            by_sc.setdefault(r["scenario"], []).append(r)
    out = []
    for k in keys:
        diffs, n_with, n_without, p_with, p_without = [], 0, 0, 0, 0
        for sid, rs in by_sc.items():
            w = [passed[(r["scenario"], r["repeat"])] for r in rs if k in r["entries_present"]]
            wo = [passed[(r["scenario"], r["repeat"])] for r in rs if k not in r["entries_present"]]
            n_with += len(w); n_without += len(wo); p_with += sum(w); p_without += sum(wo)
            if w and wo:
                diffs.append(sum(w) / len(w) - sum(wo) / len(wo))
        out.append({"entry": k, "with": f"{p_with}/{n_with}", "without": f"{p_without}/{n_without}",
                    "effect": round(sum(diffs) / len(diffs), 3) if diffs else None})
    return out


def cmd_effects(args) -> int:
    out_dir = REPO / "results" / "admission" / args.tag
    if not out_dir.is_dir() or out_dir.is_symlink():
        sys.exit("expected an existing admission batch")
    journal = Journal(out_dir, family="admission")
    with journal.exclusive(1):
        runs = _index(out_dir / "runs.jsonl")
        journal.inspect(runs)
        return _score(args, out_dir, runs)


def _score(args, out_dir, runs):
    grades = read_response(Path(args.grades))
    valid = {(row["scenario"], row["repeat"]) for row in runs if not row.get("error")}
    passed = {}
    for sid, group in grades.items():
        if not isinstance(group, dict):
            sys.exit("expected a mapping of repeat to true or false")
        for rep, value in group.items():
            if not re.fullmatch(r"[1-9][0-9]*", rep) or (sid, int(rep)) not in valid or type(value) is not bool:
                sys.exit("expected a JSON boolean for a successful admission run; omit ungraded runs")
            passed[sid, int(rep)] = value
    if not passed:
        sys.exit("no graded admission runs")
    rows = effects(runs, passed)
    for row in sorted(rows, key=lambda r: (r["effect"] is None, r["effect"])):
        drop = row["effect"] is not None and row["effect"] <= args.threshold
        print(f"{row['entry']:45s} with {row['with']:>6s}  without {row['without']:>6s}  effect {row['effect']!s:>7s}  {'DROP' if drop else ''}")
    write_atomic(out_dir / "effects.json", json.dumps(
        {"threshold": args.threshold, "rows": rows}, ensure_ascii=False, indent=1, allow_nan=False
    ) + "\n")
    return 0


def cmd_build(args) -> int:
    lib = REPO / args.lib
    keys = entries(lib)
    drop = {d for d in args.drop.split(",") if d}
    unknown = drop - set(keys)
    if unknown:
        sys.exit(f"not in {args.lib}: {sorted(unknown)}")
    write_subset(lib, set(keys) - drop, REPO / args.out)
    print(f"{args.out}: {len(keys) - len(drop)} of {len(keys)} entries kept; dropped {sorted(drop)}")
    return 0


def main() -> int:
    ap = argparse.ArgumentParser()
    sub = ap.add_subparsers(dest="cmd", required=True)
    r = sub.add_parser("run")
    r.add_argument("--lib", required=True)
    r.add_argument("--scenarios", required=True)
    r.add_argument("--repeats", type=int, default=10)
    r.add_argument("--tag")
    r.add_argument("--seed", default="2026-11-22")
    r.add_argument("--max-steps", type=int, default=100)
    r.add_argument("--metrics", action="store_true")
    r.add_argument("--max-starts", type=int, help="persisted limit on pilot starts, failures included")
    r.add_argument("--retry-failed", action="store_true", help="retry after checking usage and reset")
    e = sub.add_parser("effects")
    e.add_argument("--tag", required=True)
    e.add_argument("--grades", required=True)
    e.add_argument("--threshold", type=float, default=-0.15, help="entries with an effect at or below this are marked DROP")
    b = sub.add_parser("build")
    b.add_argument("--lib", required=True)
    b.add_argument("--drop", default="")
    b.add_argument("--out", required=True)
    args = ap.parse_args()
    if args.cmd == "run" and args.tag is None:
        if args.retry_failed:
            ap.error("--retry-failed requires an explicit --tag")
        args.tag = time.strftime("adm-%Y%m%d-%H%M%S")
    if args.cmd in ("run", "effects") and not re.fullmatch(r"[\w-][\w.+-]*", args.tag):
        ap.error("expected a single admission tag")
    return {"run": cmd_run, "effects": cmd_effects, "build": cmd_build}[args.cmd](args)


if __name__ == "__main__":
    sys.exit(main())
