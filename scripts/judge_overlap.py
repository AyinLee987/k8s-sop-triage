"""R368. Reconcile each historical V4 ballot with the actual paired grading inputs."""

import json
import re

from scripts import handoff_acceptance as historical
from scripts import history_revision_score as grading
from scripts import mail_factor_result as mail
from scripts import skip_live_result as live

h, need, v4 = historical.h, historical.need, mail.q.grade
DOC = mail.DOC.with_name("JUDGE_INPUTS.json")
DIGEST = "91d6ef4f3de1986ab5082cb089620e3f954f88ba5d8faf0c129b0687f0cb2bb5"
FOLDERS = {
    "287": "grade287",
    "313": "grade313",
    "316": "timing316/grades",
    "318": "jitter318/grades",
    "365": "skip365/grades",
    "367": "mail367/grades",
}


def label(site):
    era, case = site.split("-")
    # Only the target order and decidability are reused for H cases.
    # Their private packets contain their own application/network answer keys.
    return "FL08" if era in ("316", "318") else case


def panels(root=None):
    """Only readback uses private evidence. Public scoring uses the locked projections."""
    entries = {}
    for era, study in {**historical.STUDIES, "365": live, "367": mail}.items():
        doc = h.get(study.DOC)
        if era in historical.STUDIES:
            need(h.digest(doc) == historical.INPUTS[era])
            reader = study.recover
        else:
            need(h.digest(doc) == study.DIGEST)
            reader = study.readback
        if root is not None:
            need(reader(root) == doc)
        data = doc.get("data", doc)
        jobs, votes = (
            (data["grade_jobs"], data["grade"])
            if era == "287"
            else (data["jobs"], data["grades"])
        )
        need(jobs.keys() == votes.keys())
        for j, job in jobs.items():
            case, arm, copy, judge = ["FV07", *job] if era == "367" else job
            site = era + "-" + case
            key = f"{site}/{arm}/{copy}"
            need(judge in (1, 2) and copy in (1, 2) and not votes[j]["issue"])
            group = entries.setdefault(key, {})
            mark = grading.judge(label(site), votes[j]["marks"])
            need(judge not in group and mark is not None)
            group[judge] = (j, mark)
    need(all(set(pair) == {1, 2} for pair in entries.values()))
    return {key: [pair[1], pair[2]] for key, pair in sorted(entries.items())}


def identify(site, folder, mark):
    request = h.get(folder / "input.json")
    shape = h.get(folder / "schema.json")
    text = request["prompt"]
    need(request == {"prompt": text, "model": h.EDITOR, "effort": "high"})
    need(text.startswith(v4.INSTRUCTIONS) and shape == v4.SHAPE)
    packet = json.loads(text.removeprefix(v4.INSTRUCTIONS))
    raw = (folder / "events.jsonl").read_bytes()
    result = h.decode(raw, folder, False)["result"]
    need(v4.inspect(label(site), result) == mark)
    quotes = [c["quote"] for c in result["causes"]]
    return h.digest([request, shape]), packet["answer"], quotes


def recover(root):
    out = {}
    for key, pair in panels(root).items():
        site = key.split("/")[0]
        folder = root / FOLDERS[site.split("-")[0]]
        a, b = [identify(site, folder / job, mark) for job, mark in pair]
        need(a[:2] == b[:2])
        # No report excerpts, private event IDs or timestamps leave the workspace.
        out[key] = {
            "input": a[0],
            "same_literal_quote": [
                x == y and bool(x.strip()) and x in a[1]
                for x, y in zip(a[2], b[2], strict=True)
            ],
        }
    return out


def verified():
    index = h.get(DOC)
    need(h.digest(index) == DIGEST)
    data = panels()
    need(index.keys() == data.keys())
    for key, pair in data.items():
        row = index[key]
        need(re.fullmatch("[a-f0-9]{64}", row["input"]))
        quotes = row["same_literal_quote"]
        need(
            len(quotes) == len(pair[0][1]["causes"])
            and all(type(x) is bool for x in quotes)
        )
    return {
        k: {**index[k], "votes": [mark for _, mark in pair]} for k, pair in data.items()
    }
