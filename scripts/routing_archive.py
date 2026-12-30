"""R320. Bind public directions and individual double grades to the sealed reports."""

import json
from pathlib import Path

from scripts import jitter_score as jitter
from scripts import probe_timing_score as timing
from scripts import ticket_probe_archive as source

h, need = jitter.h, jitter.need
TARGET = jitter.audit.fx.NAME
STUDIES = (("316", timing, 34), ("318", jitter, 18))


def side(roots):
    """Abstain on a shared target, a repeated recommendation entry or a non-direction."""
    matches = [(names, kind) for names, _, kind in roots or [] if TARGET in names]
    if len(matches) != 1:
        return None
    names, kind = matches[0]
    return kind if names == [TARGET] and kind in ("app", "network") else None


def _releases():
    for era, study, count in STUDIES:
        lock = study.load_inputs()
        record = h.get(study.DOC)
        need(h.digest(record) == study.DIGEST and record["input"] == study.INPUT)
        need(study.verified() == record["results"])
        data = record["data"]
        labels = {tuple(z["job"]): z["roots"] for z in data["labels"]}
        need(len(labels) == len(data["labels"]) == count)
        yield era, study, lock, data, labels


def _key(era, job):
    case, arm, copy = job
    return f"{era}-{case}-{arm}-{copy}"


def index():
    """Public metadata only. Count distinct submitted drafts, never the R316 aliases."""
    out = {}
    for era, study, lock, data, labels in _releases():
        # Read individual copies before the R316 supplemental G arm is split off.
        panels = timing.scheduled_panels(lock, data, study.trial.grade_order)
        for job, roots in labels.items():
            case, arm, copy = job
            item = lock["observations"][case]
            route = item["simple"]
            signal = None
            if era == "318" and route and route[0] == TARGET:
                signal = jitter.signal(item)
            out[_key(era, job)] = {
                "side": side(roots),
                "signal": signal,
                "truth": study.audit.fx.CASES[case],
                "passed": panels[case][arm]["copies"][copy - 1] == "yes",
            }
    need(len(out) == 52)
    return out


def _notes(folder, lock):
    notes = {}
    for row in jitter.audit.receipt(folder):
        case = row["case"]
        expected = lock["observations"][case]["cues"]["notes"]
        path = folder / "seats" / row["seats"]["A"] / "visible.jsonl"
        lines = path.read_text(encoding="utf8").splitlines() if path.exists() else []
        texts = [json.loads(line)["note"] for line in lines]
        need(all(type(t) is str for t in texts))
        need([h.digest(t) for t in texts] == [note["digest"] for note in expected])
        notes[case] = texts
    need(notes.keys() == lock["observations"].keys())
    return notes


def recover(root):
    """Read existing sessions only. Return the exact report text without its review metadata."""
    root = Path(root)
    out = {}
    for era, study, lock, data, labels in _releases():
        reviews, answers = study.trial.review(root, lock, run=False)
        need(reviews == data["reviews"] and answers.keys() == labels.keys())
        # Bind the complete set of reports to the original anonymous grading prompts.
        stage = study.trial.grades(answers)
        need(
            stage.jobs == data["jobs"]
            and h.digest(stage.seal()) == data["grade_digest"]
        )
        notes = _notes(root / study.audit.FOLDER, lock) if era == "318" else {}
        for job, report in answers.items():
            case, arm, _ = job
            need(type(report) is str and bool(report.strip()))
            need(source.labels(report) == labels[job])
            out[_key(era, job)] = {
                "report": report,
                "notes": notes[case] if era == "318" and arm == "original" else [],
            }
    need(len(out) == 52)
    return out
