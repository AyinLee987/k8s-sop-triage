"""Evidence coordinates only. Do not expose raw reports or internal reasoning."""

import json
import re

from scripts.log_source_claims import ordered, prose
from scripts.shift_caller import SOURCE
from triage.catalog_coach import context


def origin(messages):
    turns = [j for j, m in enumerate(messages) if m["role"] == "assistant"]
    public = prose(messages)
    if len(turns) != 19 or set(public) != {"1", "2", "19"}:
        raise ValueError("changed public decisions")
    calls = [
        c["function"] for j in turns[:-1] for c in messages[j].get("tool_calls") or []
    ]
    before = [
        public["1"],
        public["2"],
        *(json.dumps(c, ensure_ascii=False) for c in calls),
    ]
    if len(calls) != 35 or any(
        re.search(r"GetProduct|ListProducts", t, re.IGNORECASE) for t in before
    ):
        raise ValueError("re-read earlier explicit method mentions")
    visible = [note for j in turns if (note := context(messages[:j]))]
    if not visible:
        raise ValueError("lost reference evidence")
    first = visible[0]
    lines = public["19"].splitlines()
    report = json.loads(lines[113])
    if (
        report["unexplained"][0] != SOURCE
        or "若逐个查商品" not in lines[78]
        or "GetProduct 的 5 次查询" not in report["not_causes"][0]["why"]
        or "rec 若只用一次批量 ListProducts"
        not in report["root_causes"][0]["alternatives"][0]["why_not_ruled_out"]
    ):
        raise ValueError("re-read caller claims")
    return {
        "nonempty_assistant_text": [int(n) for n in public],
        "prior_calls": len(calls),
        "available_from": first["decision"],
        "version_label": first["source_tag"],
        **{k: first[k] for k in ("image", "lists")},
        "reviewed_submission": 19,
        "reviewed_field": "unexplained.0",
    }


if __name__ == "__main__":
    (history,) = (h for case, h, _ in ordered() if case == "FL04-r2")
    print(json.dumps(origin(history), indent=2))
