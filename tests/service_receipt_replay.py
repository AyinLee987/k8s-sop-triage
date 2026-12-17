"""Synthetic failed or incomplete replies at the adopted read, without dispatch."""

from __future__ import annotations

import json
import sys
from collections import Counter
from pathlib import Path

if __name__ == "__main__":
    sys.path[:0] = [str(Path.cwd()), str(Path(__file__).resolve().parent)]

import service_ready_coverage_replay as cases

from triage import decision_correction, service_recovery

lab = cases.lab
_require = lab._require
_DAMAGE = {
    "error_with_rows": "diagnostic",
    "error_alone": "diagnostic",
    "status": "unverified",
    "return_code": "unverified",
    "truncated": "unverified",
    "count": "unverified",
    "scope": "unverified",
    "empty": "empty",
    "wrong_service": "nonempty",
    "missing_name": "nonempty",
}


def _alter(history, damage):
    _require(damage in _DAMAGE)
    reply = history[-1]
    if damage == "status":
        reply["status"] = "error"
        return
    if damage == "return_code":
        reply["return_code"] = 1
        return
    if damage == "truncated":
        reply["content"] = reply["content"][:-2]
        return
    text = reply["content"]
    start = text.index('{"scope":')
    data = json.loads(text[start:])
    if damage in ("error_with_rows", "error_alone"):
        data["stderr"] = "synthetic error"
    if damage in ("empty", "error_alone"):
        data.update(results=[], matches_found=0, total_items_processed=0)
    if damage == "count":
        data["matches_found"] = True
    if damage == "scope":
        data["scope"]["namespace"] = "other"
    if damage == "wrong_service":
        row = data["results"][0]
        row["svc"] = "frontend" if row["svc"] != "frontend" else "cartservice"
    if damage == "missing_name":
        data["results"][0]["ports"][0]["name"] = None
    reply["content"] = text[:start] + json.dumps(data)


def collect():
    adoption = {"issued": 3, "turn": 2, "kind": "address_field", "position": 1, "receipt": "awaiting"}
    total = Counter()
    damaged = Counter()
    for name in lab.control._PORTS:
        for mode in lab._MODES:
            for damage in (None, *_DAMAGE):
                observations = []
                for reverse in (False, True):
                    history = cases._history(name, lab._fixture(name, mode), reverse)
                    if damage:
                        _alter(history, damage)
                    receipt, _ = decision_correction._receipt(history, adoption)
                    _require(receipt == _DAMAGE.get(damage, "nonempty"))
                    view = service_recovery._check(history, adoption, receipt)
                    _require(view["service"] == name and view["trigger"] == 2 and view["checked"] == 3)
                    _require(2 not in view["basis"])
                    observations.append(view)
                note, other = observations
                _require(note == other)
                if mode in ("selector", "service_target"):
                    _require(note["state"] == lab._expected(mode, True) and note["basis"] == [1])
                elif damage:
                    _require(note["state"] == "review")
                    _require(note["basis"] == ([1, 3] if damage == "missing_name" else []))
                else:
                    expected = "ready_ports_match" if mode == "aligned" else lab._expected(mode, True)
                    _require(note["state"] == expected and note["basis"] == [1, 3])
                (damaged if damage else total)[note["state"]] += 1
    return {
        "version": 1,
        "synthetic": True,
        "normal": total,
        "altered": damaged,
        "variants": len(_DAMAGE),
        "orders": 2,
    }


if __name__ == "__main__":
    print(json.dumps(collect(), sort_keys=True))
