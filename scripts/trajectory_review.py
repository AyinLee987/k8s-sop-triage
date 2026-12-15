"""Blind review batches and local, reference-checked reconciliation. No model invocation."""

from __future__ import annotations

import argparse
import json
import random
import re
import sys
import tempfile
import uuid
from collections import Counter
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from scripts.review_worker import validate_trace
from triage import catalog_scope, symptom_scope
from triage.frontend_failures import evidence
from triage.holmes_io import read_response
from triage.reviewer import candidate, digest, markdown, packet, propose
from triage.trajectory import review


def write(path, obj):
    with path.open("x", encoding="utf8", newline="\n") as file:
        if isinstance(obj, str):
            file.write(obj)
        else:
            json.dump(obj, file, ensure_ascii=False, indent=2, allow_nan=False)
            file.write("\n")


def sources(src):
    if src.is_symlink():
        raise ValueError("use regular files, not symlinks")
    if src.is_dir():
        files = [p for p in src.iterdir() if re.fullmatch(r"FL\d+-r\d+\.json|incident\.json", p.name)]
    else:
        files = [src]
    if not files or any(
        not p.is_file()
        or p.is_symlink()
        or not re.fullmatch(r"FL\d+-r\d+\.json|incident\.json|trace\.json", p.name)
        for p in files
    ):
        raise ValueError("expected a learning directory, FLxx-rN.json, trace.json or incident.json")
    random.SystemRandom().shuffle(files)
    return files


def prepare(src, out):
    files = sources(src)
    out.mkdir(parents=True, exist_ok=False)
    share, private = out / "packets", out / "local"
    share.mkdir()
    private.mkdir()
    index, totals, flags = {}, Counter(), Counter()
    from triage import diagnosis_draft

    scope_notes, catalog_notes, syntax_notes = {}, {}, {}
    for f in files:
        ticket = uuid.uuid4().hex
        raw = read_response(f)
        trace = review(raw)
        validate_trace(trace)
        task = packet(trace, ticket)
        folder = private / ticket
        folder.mkdir()
        write(share / f"{ticket}.json", task)
        view = symptom_scope.inspect(raw, trace, evidence(raw, trace["events"]))
        note = symptom_scope.markdown(view)
        if view["measurement"]:
            write(folder / "scope.json", view)
        if view["separate"]:
            scope_notes[f.name] = (ticket, note)
        catalog = catalog_scope.inspect(raw, trace)
        if catalog:
            write(folder / "catalog.json", catalog)
            path_note = catalog_scope.markdown(catalog)
            catalog_notes[f.name] = (ticket, path_note)
            note += "\n" + path_note
        syntax = diagnosis_draft.diagnostic(raw, trace)
        if syntax:
            write(folder / "syntax.json", syntax)
            syntax_text = diagnosis_draft.markdown(syntax)
            syntax_notes[f.name] = (ticket, syntax_text)
            note += "\n" + syntax_text
        write(folder / "review.md", markdown(trace) + ("\n" + note if note else ""))
        reply = propose(task)
        write(folder / "baseline.json", reply)
        write(folder / "candidate.json", candidate(raw, task, reply))
        totals[trace["state"]] += 1
        flags.update(x["code"] for x in trace["findings"])
        index[ticket] = {
            "source": f.name,
            "record_digest": digest(raw),
            "digest": task["digest"],
            "state": trace["state"],
            "baseline_edits": len(reply["edits"]),
        }
    if scope_notes:
        notes = ["# 伴随现象与主诉", "", "只建议分开展示，不更改原始根因、复核权限或判分。", ""]
        for name, (ticket, note) in sorted(scope_notes.items()):
            notes.extend([f"## [{name}]({ticket}/review.md)", "", note.replace("## 监控数字", "### 监控数字")])
        write(private / "scope.md", "\n".join(notes))
    if catalog_notes:
        notes = ["# 商品推荐调用关系核对", "", "以下为本地源码对照。未改写原报告或历史评分。", ""]
        for name, (ticket, entry) in sorted(catalog_notes.items()):
            notes.extend([f"## [{name}]({ticket}/review.md)", "", entry.replace("## 推荐详情", "### 推荐详情")])
        write(private / "catalog.md", "\n".join(notes))
    if syntax_notes:
        notes = ["# 可核对的标点修正", "", "下列报告未通过原始格式验证，仅在内存中验证修正建议。", ""]
        for name, (ticket, entry) in sorted(syntax_notes.items()):
            notes.extend([f"## [{name}]({ticket}/review.md)", "", entry.replace("## 报告格式", "### 报告格式")])
        write(private / "syntax.md", "\n".join(notes))
    write(private / "index.json", index)
    summary = {
        "runs": len(index),
        "states": dict(totals),
        "findings": dict(flags),
        "baseline_edits": sum(entry["baseline_edits"] for entry in index.values()),
        "scope_notes": len(scope_notes),
        "catalog_notes": len(catalog_notes),
        "syntax_notes": len(syntax_notes),
    }
    write(private / "summary.json", summary)
    return summary


def reconcile(src, batch, replies, out):
    """Only accept answers to this batch. The reviewer never receives local/index.json."""
    index = read_response(batch / "local" / "index.json")
    files = {p.name: p for p in sources(src)}
    paths = list(replies.iterdir())
    if not paths:
        raise ValueError("empty reply directory")
    out.mkdir(parents=True, exist_ok=False)
    results = {}
    for path in paths:
        ticket = path.stem
        if (
            path.is_symlink()
            or not path.is_file()
            or not re.fullmatch(r"[a-f0-9]{32}\.json", path.name)
            or ticket not in index
            or path.stat().st_size > 128000
        ):
            raise ValueError("invalid reply file")
        entry = index[ticket]
        source = files.get(entry["source"])
        if not source:
            raise ValueError("source missing")
        raw = read_response(source)
        task = packet(review(raw), ticket)
        if digest(raw) != entry["record_digest"] or task["digest"] != entry["digest"]:
            raise ValueError("stale source or changed screening rules")
        results[ticket] = candidate(raw, task, read_response(path))
    for ticket, result in results.items():
        write(out / f"{ticket}.json", result)
    summary = {
        "runs": len(index),
        "received": len(results),
        "missing": len(index) - len(results),
        "proposed": sum(v["state"] == "proposed" for v in results.values()),
    }
    write(out / "summary.json", summary)
    return summary


def publish_incident(folder):
    """Publish one complete, local bundle at most once. No remote calls or cluster access."""
    dest = folder / "review"
    if dest.is_symlink():
        raise ValueError("unexpected review link")
    if dest.exists():
        if not (dest / "local" / "summary.json").is_file():
            raise ValueError("incomplete destination")
        return "exists"
    incident = folder / "incident.json"
    if incident.is_symlink() or not incident.is_file():
        raise ValueError("missing incident")
    record = read_response(incident)
    if record.get("record_only") or record.get("error") or not record.get("finished_at"):
        return "skipped"
    with tempfile.TemporaryDirectory(dir=folder, prefix=".review-") as tmp:
        staged = Path(tmp) / "batch"
        prepare(incident, staged)
        try:
            staged.rename(dest)
        except OSError:
            if not dest.is_symlink() and (dest / "local" / "summary.json").is_file():
                return "exists"
            raise
    return "published"


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("source", type=Path)
    parser.add_argument("--out", type=Path, required=True, help="new directory")
    parser.add_argument("--batch", type=Path, help="original batch when processing reviewer replies")
    parser.add_argument("--replies", type=Path, help="directory with one <ticket>.json per received answer")
    args = parser.parse_args(argv)
    if bool(args.batch) != bool(args.replies):
        parser.error("--batch and --replies must be supplied together")
    try:
        if args.batch:
            summary = reconcile(args.source, args.batch, args.replies, args.out)
        else:
            summary = prepare(args.source, args.out)
    except (ValueError, TypeError, OSError, RecursionError) as error:
        parser.exit(
            2, f"Review not completed ({type(error).__name__}). Check inputs and use a fresh output path.\n"
        )
    print(json.dumps(summary, sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
