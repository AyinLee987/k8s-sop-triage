"""Compare final diagnosis readers on one unsent answer. Never emit prose or grading claims."""

from __future__ import annotations

from triage import cart_claim, diagnosis_draft, dispatch_review, holmes_io, trajectory

_LIMIT = 12


def _keys(obj, expected, path):
    for key in sorted(expected - obj.keys()):
        yield path + key, "missing"
    if obj.keys() - expected:
        # Keep names of arbitrary extra keys private.
        yield path.removesuffix(".") or "report", "extra"


def _deviations(report):
    """Explain the conservative punctuation filter. Do not impose it on the batch or scorer."""
    yield from _keys(report, diagnosis_draft._TOP, "")
    if "explanation" in report and not diagnosis_draft._text(report["explanation"]):
        yield "explanation", "text"
    if "unexplained" in report and not diagnosis_draft._prose(report["unexplained"]):
        yield "unexplained", "list"
    for name in ("root_causes", "not_causes"):
        if name not in report:
            continue
        if type(report[name]) is not list:
            yield name, "list"
            continue
        for i, item in enumerate(report[name]):
            path = f"{name}.{i}"
            if type(item) is not dict:
                yield path, "object"
                continue
            if name == "not_causes":
                if not diagnosis_draft._row(item, "object why"):
                    yield path, "exclusion"
                continue
            if diagnosis_draft._cause(item):
                continue
            yield from _keys(item, diagnosis_draft._ROOT_FIELDS, path + ".")
            for key in ("object", "cause", "explains"):
                if key in item and not diagnosis_draft._text(item[key]):
                    yield f"{path}.{key}", "text"
            for key, options in (
                ("role", ("primary", "secondary")),
                ("mechanism", tuple(trajectory.MECHANISMS)),
                ("confidence", ("high", "medium", "low")),
            ):
                if key in item and item[key] not in options:
                    yield f"{path}.{key}", "choice"
            if "evidence" in item and not diagnosis_draft._prose(item["evidence"]):
                yield f"{path}.evidence", "list"
            if "alternatives" in item:
                options = item["alternatives"]
                if type(options) is not list or not all(
                    diagnosis_draft._row(option, "mechanism why_not_ruled_out would_separate")
                    and option["mechanism"] in trajectory.MECHANISMS
                    for option in options
                ):
                    yield f"{path}.alternatives", "alternatives"


def _punctuation(content):
    # A pointer for local review. Never turn a proposed correction into
    # evidence of a readable report or feed it to an answer consumer.
    note = diagnosis_draft.suggest(content)
    if not note:
        return None
    return {
        "kind": note["kind"],
        "ambiguous_pairs": note["alternative_splits"],
        "trailing_markers": note["trailing_markers"],
        "locations": [{"line": c["line"], "column": c["column"]} for c in note["changes"]],
    }


def inspect(pending):
    """The input must be an unsigned final message without a cached token count."""
    try:
        if not cart_claim._pending_answer(pending):
            return None
        content = pending["content"]
        report, status = holmes_io.diagnosis_block(content)
        batch = status
        readable = supported = False
        punctuation = None
        strict = None
        problems = []
        total = 0
        if report is not None:
            if not holmes_io.valid_batch_claims(report.get("root_causes")):
                batch = "invalid_claims"
            readable = trajectory.parse_report({"result": content}) is not None
            supported = cart_claim._report(pending) is not None
            strict = diagnosis_draft._v4(report)
            if not strict:
                for path, reason in _deviations(report):
                    total += 1
                    if total <= _LIMIT:
                        problems.append({"field": path, "reason": reason})
        elif status == "malformed":
            punctuation = _punctuation(content)
        try:
            span = holmes_io.json_fence(content.strip())
            framing = (
                "multiple"
                if span and span.blocks > 1
                else "fenced"
                if span
                else "bare"
                if report is not None
                else "other"
            )
        except ValueError:
            framing = "broken"
        return {
            "version": 1,
            "final": status,
            "framing": framing,
            "batch": batch,
            "readable": readable,
            "scope_supported": supported,
            "v4_filter": strict,
            "deviations": problems,
            "deviation_count": total,
            "punctuation": punctuation,
        }
    except dispatch_review._INVALID:
        return None
