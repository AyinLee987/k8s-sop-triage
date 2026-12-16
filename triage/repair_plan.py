"""Keep the final Holmes repair decision and the archived structured plan aligned."""

from __future__ import annotations

import json
from hashlib import sha256

from triage import holmes_io, remediate

REVISION = "holmes-plan-v1"


def digest(answer: str) -> str:
    return sha256(answer.encode("utf-8")).hexdigest()


def final_json(answer: str) -> tuple[dict | None, str]:
    """Never fall back to an example or nested object when the final decision is incomplete."""
    body = answer.strip()
    try:
        if body.endswith("```"):
            span = holmes_io.json_fence(body, lowercase_only=True)
            if not span or span.end != len(body):
                return None, "missing final JSON fence"
            body = body[span.body_start : span.body_end]
            # Keep the action grammar stricter than the diagnosis grammar.
            if "```json" in body:
                return None, "ambiguous plan marker"
        plan = holmes_io.parse_json(body)
        # An ASCII result can still contain an escaped lone surrogate. Catch it
        # before a write, not while publishing the UTF-8 record after a trial.
        json.dumps(plan, ensure_ascii=False, allow_nan=False).encode("utf-8")
    except (ValueError, RecursionError):
        return None, "invalid final JSON plan"
    if not isinstance(plan, dict):
        return None, "final JSON must be an object"
    return plan, ""


def actionable_plan(answer: str) -> tuple[dict | None, str]:
    plan, error = final_json(answer)
    if error:
        return None, error
    problem = remediate.plan_problem(plan)
    return (None, problem) if problem else (plan, "")


def _matches(rnd, index, bound):
    # Legacy loop outputs carried the full answer and parser status but no digest.
    # Never trust a partial upgrade or infer an empty plan from missing fields.
    answer = rnd.get("answer")
    if (
        not isinstance(answer, str)
        or type(rnd.get("round")) is not int
        or rnd["round"] != index
        or "plan" not in rnd
        or "plan_error" not in rnd
        or ("answer_sha256" in rnd) != bound
        or (bound and digest(answer) != rnd["answer_sha256"])
    ):
        return False
    plan, error = actionable_plan(answer)
    return error == rnd["plan_error"] and holmes_io._same_json(plan, rnd["plan"])


def check(record, *, first_only=False):
    """Check the evidence available to this arm. Never read subsequent answers in B or D."""
    bound = "plan_revision" in record
    if bound and record["plan_revision"] != REVISION:
        raise ValueError("unsupported repair plan revision")
    replay = bound or ("verification" in record and "max_rounds" in record)
    rounds = record["rounds"]
    if not isinstance(rounds, list):
        raise ValueError("missing repair rounds")  # noqa: TRY004 - malformed archive document
    for i, rnd in enumerate(rounds[:1] if first_only else rounds, 1):
        if type(rnd) is not dict:
            raise ValueError("invalid repair round")
        if not replay and "plan_error" not in rnd and "answer_sha256" not in rnd:
            continue
        try:
            ok = _matches(rnd, i, bound)
        except (ValueError, TypeError, OverflowError, RecursionError):
            ok = False
        if not ok:
            raise ValueError("repair plan differs from final answer")
