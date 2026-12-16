"""Version the bare V3/V4 question. Historical runs with the same CLI label used a production preface."""

from __future__ import annotations

import re

from triage import holmes_io

PLAN = "bare_prompt_versions_v1"
RECEIPT = "bare_prompt_version"
BARE = re.compile(r"命名空间 [a-z0-9-]+ 里出了问题。用户反馈：")


def version(sc: dict, requested: str = "auto") -> str:
    if requested != "auto":
        return requested
    bank = int(sc.get("bank") or 0)
    return "v4" if bank >= 4 else "v3" if bank == 3 else "v2"


def expected(frame, prompt):
    return prompt if frame == "none" and prompt in ("v3", "v4") else None


def selected(frame, requested, ids, scenarios):
    if frame != "none":
        return {}
    return {sid: v for sid in ids if (v := expected(frame, version(scenarios[sid], requested)))}


def matches(data, wanted):
    """The actual question must lead any recorded initial user message. Holmes can append tool instructions."""
    if wanted is None:
        return RECEIPT not in data
    prompt = data.get("prompt")
    if (
        wanted not in ("v3", "v4")
        or data.get(RECEIPT) != wanted
        or data.get("frame") != "none"
        or data.get("prompt_version") != wanted
        or not isinstance(prompt, str)
        or not BARE.match(prompt)
    ):
        return False
    if "messages" not in data and "conversation_history" not in data:
        return True
    return leads_question(data, prompt)


def leads_question(data, prompt):
    """Require a transcript beginning with this complete user question, allowing extra tool lines."""
    history = holmes_io.history(data)
    if not history or not all(isinstance(msg, dict) for msg in history):
        return False
    for msg in history:
        if msg.get("role") in ("system", "developer"):
            continue
        if msg.get("role") != "user":
            return False
        text = msg.get("content")
        if (
            isinstance(text, list)
            and len(text) == 1
            and isinstance(text[0], dict)
            and text[0].get("type") == "text"
        ):
            text = text[0].get("text")
        lines = prompt.splitlines()
        return isinstance(text, str) and text.splitlines()[: len(lines)] == lines
    return False


def check_row(row, versions):
    """No backfilling of historical results with the new receipt."""
    wanted = versions.get(row["scenario"])
    if row.get("error") or not wanted:
        return RECEIPT not in row
    return row.get(RECEIPT) == wanted and row.get("prompt_version") == wanted and row.get("frame") == "none"


def check_plan(plan, rows, known):
    """Bind new bare batches to their selected versions. Existing unmarked archives remain gradeable."""
    versions = plan.get(PLAN, {})
    if PLAN in plan:
        if (
            not known
            or not isinstance(versions, dict)
            or not versions
            or plan.get("frame") != "none"
            or not versions.keys() <= set(plan.get("ids") or [])
            or any(v not in ("v3", "v4") or plan.get("prompt") not in ("auto", v) for v in versions.values())
        ):
            raise ValueError("invalid bare prompt plan")
        for row in rows:
            required = expected(plan["frame"], row.get("prompt_version"))
            if row.get("frame") != "none" or versions.get(row["scenario"]) != required:
                raise ValueError("inconsistent bare prompt assignments")
    if any(RECEIPT in r or PLAN in plan for r in rows) and not all(check_row(row, versions) for row in rows):
        raise ValueError("bare prompt receipt differs from plan")
