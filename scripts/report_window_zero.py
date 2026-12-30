"""R289. Locate a literal denial about the whole ticket in a listed secondary cause."""

from __future__ import annotations

import re
from random import Random

from scripts import secondary_audit as prior
from scripts import symptom_review_score as edits
from scripts import ticket_probe_archive as previous
from triage import symptom_scope as scope
from triage.holmes_io import diagnosis_block, json_fence

v = previous.q
h, need = v.h, v.need
ARMS = ("A", "B", "C")
SIGN = "8b1ddd8adc3aece6617080b71882152f00b4a5517eb79972404d7d022e94176b"
SEED = 2026123289
WIDER = re.compile(r"贡献\s*(?:均\s*)?(?:为\s*)?(?:0(?!\d|[.．]\d)|零)")
# A sentence boundary matters: do not drop a preceding condition, negation or subset.
EXACT = re.compile(
    r"(?:^|(?<=[。！？]))\s*(?P<span>"
    r"(?:(?:这|本|该|此)(?:次|项)?(?:连接重置|重置|异常|故障|变更|超时|重启|版本切换|拒绝))?"
    r"对\s*(?P<time>(?:本次|本窗|当前|本轮|当期|本期|用户|工单)?(?:采样窗口?|采样期|窗口|时段)?)"
    r"\s*(?:全部|共)?\s*(?P<n>[1-9][0-9]{0,8})\s*(?:个|笔|条)\s*"
    r"(?P<sample>采样)?(?:用户|前端)?请求"
    r"(?:\s*(?:及|和|与)(?:其中)?\s*(?P<slow>0|[1-9][0-9]{0,8})\s*(?:个|笔|条)\s*"
    r"(?:慢请求|≥\s*180\s*(?:ms|毫秒)\s*请求))?"
    r"\s*(?:的)?贡献\s*(?:均\s*)?(?:为\s*)?(?:0|零)(?:\s*(?:ms|毫秒))?"
    r")\s*(?=$|[。！])"
)


def counts(ticket):
    if ticket.count(scope.MARKER) != 1:
        return None
    data = scope.monitor({"messages": [{"role": "user", "content": ticket}]})
    return (data["requests"], data["slow"]) if data else None


def detect(text, counts):
    """Offsets in a decoded explains field. No task identifier, service or label is an input."""

    def first(rx):
        m = rx.search(text)
        return list(m.span()) if m else None

    out = {"A": first(prior.ZERO), "B": first(WIDER), "C": None}
    need(prior.rule(text) == (out["A"] is not None))
    hits = list(EXACT.finditer(text))
    if counts is None or len(hits) != 1:
        return out
    hit = hits[0]
    if not hit["sample"] and hit["time"] in ("", "用户"):
        return out
    if int(hit["n"]) == counts[0] and (
        hit["slow"] is None or int(hit["slow"]) == counts[1]
    ):
        out["C"] = list(hit.span("span"))
    return out


def item(text, values):
    hits = detect(text, values)
    row = {
        k: None if x is None else [*x, h.digest(text[x[0] : x[1]])]
        for k, x in hits.items()
    }
    if hits["C"] is not None:
        n, slow = values
        need(detect(text, (n + 1, slow))["C"] is None)
        row["mentions_slow"] = next(EXACT.finditer(text))["slow"] is not None
        other = slow + 1 if slow < n else slow - 1
        need((detect(text, (n, other))["C"] is None) == row["mentions_slow"])
    return row


def inspect(paper):
    values = counts(paper["ticket"])
    items = {}
    for i, x in enumerate(paper["list"], 1):
        if x["role"] == "secondary":
            text = x["explains"]
            need(type(text) is str and text.strip())
            items[str(i)] = item(text, values)
    return {"counts": list(values) if values is not None else None, "items": items}


def moves(row, arm):
    need(arm in ARMS)
    return sorted(int(i) for i, item in row["items"].items() if item[arm] is not None)


def recent(root):
    lab = v.audit.complete(root / "isolated287")
    answers, _, reviews = v.review(root)
    public = previous.check()
    need(reviews == public["review"] and len(answers) == 35)
    grades, _, rows = v.execute(root)
    need(
        rows == public["grade"]
        and previous.score.summarize(grades) == public["summary"]
    )
    out = {}
    for key, text in sorted(answers.items()):
        k = key[0]
        block, status = diagnosis_block(text)
        need(status == "complete")
        out[key] = {
            "answer": text,
            "ticket": lab[k]["ticket"],
            "list": block["root_causes"],
        }
    return out


def reformat(text):
    old, status = diagnosis_block(text)
    need(status == "complete")
    src = text.strip()
    span = json_fence(src)
    need(span and span.body_start > 0)
    copy = src[: span.body_start] + h.encode(old) + "\n" + src[span.body_end :]
    need(diagnosis_block(copy) == (old, "complete"))
    return copy


def treatment(paper):
    candidates = moves(inspect(paper), "C")
    if not candidates:
        return {}
    original = paper["answer"]
    return {
        "original": original,
        "format": reformat(original),
        "annex": edits.revised(paper, candidates),
    }


def design(papers):
    answers = {
        (*k, variant): draft
        for k, p in papers.items()
        for variant, draft in treatment(p).items()
    }
    rng = Random(SEED)
    keys = sorted(answers)
    jobs = v.t.numbered(
        [[*key, r] for r in (1, 2) for key in rng.sample(keys, len(keys))]
    )
    prompts = {
        j: v.grade.prompt(a, answers[a, b, c, d]) for j, (a, b, c, d, _) in jobs.items()
    }
    need(len(jobs) == len(keys) * 2 <= 84)
    return v.t.Stage(
        h.EDITOR,
        v.grade.SHAPE,
        jobs,
        prompts,
        lambda j, x: v.grade.inspect(jobs[j][0], x),
    )


def execute(root, *, run=False):
    stage = design(recent(root))
    need(
        stage.jobs and h.digest(stage.seal()) == SIGN and stage.model == "gpt-6.3-astra"
    )
    folder = root / "window289"
    if run:
        folder.mkdir()
    rows = v.sessions.execute(stage, folder, run)
    v.readback(stage, folder, rows)
    need(
        sum(f.stat().st_size for f in folder.rglob("*") if f.is_file()) < 128 * 1024**2
    )
    return stage.jobs, v.sessions.project(rows)
