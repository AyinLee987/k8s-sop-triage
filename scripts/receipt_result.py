"""R370. Publish the permission failure without treating unsubmitted reports as errors."""

import json

from scripts import receipt_input as original

grade, h, need = original.grade, original.h, original.need
a = original.audit
DOC = original.DOC.with_name("RECEIPT_STOP.json")
DIGEST = "6950224092b7441a502fd073a102739ee25562192c1c351c4c9f1abda2f04f73"


def evidence(d):
    cli = h.get(d / "cli.json")
    warning = "immediately rejects approval requests" in (d / "cli.err").read_text(
        encoding="utf8", errors="replace"
    )
    opened = float((d / "opened").read_text())
    path = d / "visible.jsonl"
    messages = (
        [json.loads(t) for t in path.read_text(encoding="utf8").splitlines()]
        if path.exists()
        else []
    )
    notes = [
        [round(v["time"] - opened, 3), h.digest(v["note"])]
        for v in messages
        if "审批" in v["note"] and "登记" in v["note"]
    ]
    path = d / "registrations.jsonl"
    rows = (
        [json.loads(t) for t in path.read_text(encoding="utf8").splitlines()]
        if path.exists()
        else []
    )
    return {
        "warning": warning,
        "approval_messages": notes,
        "record_arrivals": sum(t["method"] == "record" for t in rows),
        "process_exit": cli["returncode"],
        "inspect_attempts": cli["queries"],
        "blocked_at": [
            round(t["arrived"] / 1e9 - opened, 3)
            for t in rows
            if t["method"] == "inspect" and t["index"] is None and t["error"]
        ],
    }


def recover(root):
    folder = root / a.FOLDER
    first, pending = a.receipt(folder)
    need(
        not (folder / pending["slot"]).exists()
        and not (folder / "first-audit-ok.json").exists()
    )
    need(not (root / grade.FOLDER).exists())
    data, _ = a.intake(folder, 0)
    signals = {
        arm: evidence(folder / "seats" / name) for arm, name in first["seats"].items()
    }
    size = sum(p.stat().st_size for p in folder.rglob("*") if p.is_file())
    need(size < 768 * 1024**2)
    stopped = {
        "operator": a.OPERATOR,
        "runner": a.RUNNER,
        "cases": {first["case"]: data},
        "not_started": [pending["case"]],
        "signals": signals,
        "reason": "registration_unavailable",
        "graded": False,
    }
    verify(stopped)
    return stopped


def verify(stopped):
    first, second = grade.CASES
    need(stopped["operator"] == a.OPERATOR and stopped["runner"] == a.RUNNER)
    need(list(stopped["cases"]) == [first] and stopped["not_started"] == [second])
    need(stopped["reason"] == "registration_unavailable" and stopped["graded"] is False)
    arms = stopped["cases"][first]["arms"]
    need(arms.keys() == stopped["signals"].keys() == set(grade.ARMS))
    for name, row in arms.items():
        original.check_arm(name, row)
        original.check_steps(row)
        evidence = stopped["signals"][name]
        point = row["checkpoint"]
        need(evidence["warning"] and evidence["record_arrivals"] == 0)
        need(point["rejected_queries"] == len(evidence["blocked_at"]))
        if name != "A":
            need(point["trigger"] and not point["registered"] and not row["submitted"])
            need(
                evidence["approval_messages"]
                and evidence["process_exit"] == 0
                and not row["timeout"]
            )
            need(
                all(
                    point["at_s"] <= t <= row["elapsed"] + 0.01
                    for t, _ in evidence["approval_messages"]
                )
            )
    return stopped


def verified():
    result = h.get(DOC)
    need(h.digest(result) == DIGEST)
    return verify(result)


if __name__ == "__main__":
    result = verified()
    for k, case in result["cases"].items():
        for name, row in case["arms"].items():
            print(k, name, row["elapsed"], row["queries"], row["checkpoint"])
