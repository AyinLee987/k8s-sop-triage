"""Private diagnostics shared by the local review folder and the retrospective viewer."""

from triage import (
    cart_followup,
    cart_followup_note,
    cart_scope,
    catalog_scope,
    clock_evidence,
    currency_timing,
    diagnosis_draft,
    failure_timing,
    locust_review,
    log_arguments,
    log_assertions,
    log_coverage,
    log_stages,
    log_status,
    payment_review,
    population,
    recommendation_review,
    redirect_review,
    reported_series,
    symptom_scope,
)
from triage.frontend_failures import evidence

RENDER = {
    "scope": symptom_scope.markdown,
    "timing": failure_timing.markdown,
    "population": population.markdown,
    "payment": payment_review.markdown,
    "catalog": catalog_scope.markdown,
    "clocks": clock_evidence.markdown,
    "recommendation": recommendation_review.markdown,
    "cart": cart_scope.markdown,
    "followup": cart_followup_note.markdown,
    "redirect": redirect_review.markdown,
    "locust": locust_review.markdown,
    "currency": currency_timing.markdown,
    "arguments": log_arguments.markdown,
    "assertions": log_assertions.markdown,
    "syntax": diagnosis_draft.markdown,
    "coverage": log_coverage.markdown,
    "status": log_status.markdown,
    "stages": log_stages.markdown,
    "series": reported_series.markdown,
}


def collect(raw, trace):
    scope = symptom_scope.inspect(raw, trace, evidence(raw, trace["events"]))
    return {
        "scope": scope if scope["measurement"] else None,
        "timing": failure_timing.inspect(raw, trace, scope),
        "population": population.inspect(raw, trace),
        "payment": payment_review.inspect(raw, trace),
        "catalog": catalog_scope.inspect(raw, trace),
        "clocks": clock_evidence.inspect(raw, trace),
        "recommendation": recommendation_review.inspect(raw, trace),
        "cart": cart_scope.inspect(raw, trace),
        "followup": cart_followup.inspect(raw, trace),
        "redirect": redirect_review.inspect(raw, trace),
        "locust": locust_review.inspect(raw, trace),
        "currency": currency_timing.inspect(raw, trace),
        "arguments": log_arguments.inspect(raw, trace),
        "assertions": log_assertions.inspect(raw, trace),
        "coverage": log_coverage.inspect(raw, trace),
        "status": log_status.inspect(raw, trace),
        "stages": log_stages.inspect(raw, trace),
        "syntax": diagnosis_draft.diagnostic(raw, trace),
        "series": reported_series.inspect(raw, trace),
    }
