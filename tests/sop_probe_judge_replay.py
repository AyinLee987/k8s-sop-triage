"""Fixed probe proposals and the same synthetic Pod conditions on either revision."""

from __future__ import annotations

import json
import sys
from collections import Counter
from pathlib import Path

if __name__ == "__main__":
    sys.path[:0] = [str(Path.cwd()), str(Path.cwd() / "tests")]

from fake_cluster import NS
from sop_probe_replay import GROUPS, fixture

from triage.agents import CodeSopAgent
from triage.budget import Budget
from triage.kube import FakeRunner
from triage.llm import ChatResult, FakeLLM
from triage.tools import ReadOnlyTools

_CATEGORY = "probe_misconfigured"
_API = {"kind": "Deployment", "name": "api", "namespace": NS}
_PROOF = {
    "api_readiness_path": (
        "Pod/api-9b2c-c Readiness probe failed: HTTP probe failed with statuscode: 404",
        "readinessProbe path=/ready, port=http",
    ),
    "probe": (
        "Pod/api-6c9f-a Liveness probe failed: HTTP probe failed with statuscode: 404",
        "livenessProbe path=/healthz, port=http",
    ),
    "liveness_storm": (
        "Pod/api-6c9f-a Liveness probe failed: HTTP probe failed with statuscode: 503",
        "livenessProbe path=/health/ready, port=http",
        "Pod/api-6c9f-a Killing: failed liveness probe",
    ),
}
DAMAGE = ("other_deployment", "namespace", "resource", "event", "path", "absent", "no_fault")


def proposal(case, damage=None):
    rows = list(_PROOF.get(case, _PROOF["api_readiness_path"]))
    obj = dict(_API)
    if damage == "other_deployment":
        obj["name"] = "worker"
    if damage == "namespace":
        obj["namespace"] = "peer"
    if damage == "resource":
        obj["kind"] = "Pod"
    if damage == "event":
        rows[0] = rows[0].replace("Pod/api-", "Pod/peer-")
    if damage == "path":
        rows[1] += "-other"
    if damage == "absent":
        rows.clear()
    if damage == "no_fault":
        return {"status": "no_fault_found", "cause_category": "no_fault"}
    return {
        "status": "root_cause_found",
        "cause_category": _CATEGORY,
        "object": obj,
        "cause": "probe setting",
        "evidence": rows,
    }


def trial(case, damage=None):
    selected = proposal(case, damage)
    return run(fixture(case), selected)


def run(cluster, selected):
    tools = ReadOnlyTools(FakeRunner(cluster.handle), NS, Budget())
    model = FakeLLM([ChatResult(json.dumps(selected, ensure_ascii=False))])
    result = CodeSopAgent(model).diagnose("check", NS, tools)
    if len(model.seen) != 1 or result.notes:
        raise ValueError("unexpected fallback or turn count")
    return result.diagnosis, tools, model.seen[0][-1]["content"]


def report():
    results = {}
    for group, cases in GROUPS.items():
        rows = [(case, None) for case in cases]
        if group == "probes":
            rows += [(case, damage) for case in cases for damage in DAMAGE]
        for case, damage in rows:
            diagnosis, tools, input_text = trial(case, damage)
            counts = results.setdefault("damaged" if damage else group, Counter())
            verdict = diagnosis.status
            counts.update(
                cases=1,
                calls=tools.budget.tool_calls,
                reads=len(tools.runner.calls),
                scripted_turns=tools.budget.model_calls,
                accepted=int(verdict == "root_cause_found" and diagnosis.cause_category == _CATEGORY),
                no_fault=int(verdict == "no_fault_found"),
                unresolved=int(verdict == "undetermined"),
                visible_proof=int(
                    all(item in input_text for item in _PROOF.get(case, _PROOF["api_readiness_path"]))
                ),
            )
    return results


if __name__ == "__main__":
    print(json.dumps(report(), sort_keys=True))
