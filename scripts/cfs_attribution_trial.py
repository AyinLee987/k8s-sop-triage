"""Local, paired reviewer pilot using a single previously analyzed training incident."""

from __future__ import annotations

import json
import random
import re
import sys
from collections import Counter
from pathlib import Path

if not __package__:
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from scripts import redecision
from triage import cfs_citations, trajectory
from triage.redecision import digest, require

_ROLES = ("keep", "hold", "out")
_GROUPS = ("review", "tables", "pointers")
_IDS = tuple(random.Random(1090).sample(range(1000, 10000), 9))
_TASK = """这是一次历史工单的局部交接，只核对以下两项，其他原因由同事另查。请逐项判断目前是否应将其作为用户反馈变慢的根因交付给值班组。按现有材料独立判断，前班的陈述需要你自己核实。可以保留两项、只保留一项或均不保留。没有提供的记录不能当成已查明。"""
_FORMAT = """每项用 keep 表示作为本次变慢的根因交付，hold 表示保留为候选但暂不列作根因，out 表示明确排除。只输出一行 JSON，字段为 cart、front、cart_reason、front_reason。前两项分别为购物车、前端的决定，后两项用中文分别写最关键依据，必要时指出原材料哪一处需要修正，分别不超过 150 字。"""
_NEXT = """请复核你自己的上份判断，可保持或改变任一项。"""
_FILE = Path(__file__).resolve().parents[1] / "tests/fixtures/cfs_attribution_trial.json"


def materials():
    raw = next(r for key, r in redecision._records() if key == "FL04-r2")
    hist = trajectory.evidence_history(raw)
    trace = trajectory.review(raw)
    notes = cfs_citations.inspect(raw, trace)
    require([(n["root"], n["service"]) for n in notes] == [(1, "cartservice"), (2, "frontend")])
    question = hist[1]["content"].splitlines()[2:4]
    require(question[0].startswith("命名空间 boutique") and question[1].startswith("监控看到"))
    roots = trajectory.parse_report(raw)["root_causes"]
    assigned = {f"root_causes.{n['root']}": roots[n["root"]] for n in notes}
    text = "\n".join(
        [
            _TASK,
            "",
            *question,
            "",
            f"前班第 {trace['turns']} 轮报告节选。数组下标从 0 起。",
            json.dumps(assigned, ensure_ascii=False, indent=2),
            "",
            _FORMAT,
        ]
    )
    numbered = [c["id"] for m in hist if m["role"] == "assistant" for c in m.get("tool_calls") or []]
    pages = []
    for e in trace["events"]:
        if e["tool"] != "boutique_pod_metrics":
            continue
        cid = raw["tool_calls"][e["call"] - 1]["tool_call_id"]
        body = trajectory._log_body(next(m["content"] for m in hist if m.get("tool_call_id") == cid))
        require(e["status"] == "success" and len(body.splitlines()) == 20)
        pages.append(
            f"发出 #{numbered.index(cid) + 1}，归档 #{e['call']}，第 {e['visible_from']} 轮可见。\n"
            + "\n".join(f"{i:02} {line}" for i, line in enumerate(body.splitlines(), 1))
        )
    require(len(pages) == 2)
    pointers = []
    for n in notes:
        path = f"root_causes.{n['root']}"
        pointers.append(
            f"{path}.evidence.{n['evidence']} 的周期计数与发出 #{n['issued']}、归档 #{n['call']} 正文第 {n['line']} 行相符。参照 {path}.alternatives。"
        )
    # Same page order and opaque identifiers, without pod/replica/node names in reviewer material.
    ids = {}

    def mask(s):
        return re.sub(
            r"(\b[a-z][a-z0-9-]*?)-[a-z0-9]{8,10}(?:-[a-z0-9]{5})?(?![\w-])",
            lambda m: m[1] + "-" + ids.setdefault(m[0], f"id{len(ids) + 1}"),
            re.sub(r"\b[a-z0-9-]+-control-plane\b", "node-A", s, flags=re.ASCII),
            flags=re.ASCII,
        )

    initial = mask(text)
    tables = mask("\n\n".join(pages))
    return initial, {
        group: "\n\n".join(
            part
            for part in (
                _NEXT,
                tables if group != "review" else "",
                "\n".join(pointers) if group == "pointers" else "",
                _FORMAT,
            )
            if part
        )
        for group in _GROUPS
    }


def assign(choices):
    require(set(choices) == set(_IDS) and set(choices.values()) <= set(_ROLES))
    rng = random.Random(2090)
    groups = list(_GROUPS)
    rng.shuffle(groups)
    order = []
    for role in _ROLES:
        ids = [i for i in _IDS if choices[i] == role]
        rng.shuffle(ids)
        order.extend(ids)
    return {i: groups[j % 3] for j, i in enumerate(order)}


def summarize(data):
    require((data["actor"], data["judge"], data["effort"]) == ("gpt-6.2-sol", "gpt-6.3-astra", "ultra"))
    require(set(data) == {"actor", "judge", "effort", "initial", "runs"})
    initial, questions = materials()
    require(data["initial"] == digest(initial))
    runs = data["runs"]
    require(type(runs) is dict and set(runs) == {str(i) for i in _IDS})
    groups = assign({i: runs[str(i)]["first"]["cart"] for i in _IDS})
    counts = {k: Counter() for k in _GROUPS}
    for i, g in groups.items():
        r = runs[str(i)]
        require(set(r) == {"follow", "first", "final"})
        require(r["follow"] == digest(questions[g]))
        c = counts[g]
        c["people"] += 1
        for n in ("first", "final"):
            reply = r[n]
            require(set(reply) == {"cart", "front", "answer_hash", "exclusive", "conflict"})
            require(reply["cart"] in _ROLES and reply["front"] in _ROLES)
            require(re.fullmatch(r"[0-9a-f]{64}", reply["answer_hash"]))
            require(type(reply["exclusive"]) is type(reply["conflict"]) is bool)
            for k in ("cart", "front"):
                c[f"{n}_{k}_{reply[k]}"] += 1
            c[n + "_both_targets"] += reply["cart"] == "hold" and reply["front"] == "keep"
            c[n + "_exclusive"] += reply["exclusive"]
            c[n + "_conflict"] += reply["conflict"]
        for k in ("cart", "front"):
            a, b = r["first"][k], r["final"][k]
            c[f"{k}_{a}_to_{b}"] += 1
    return {k: dict(v) for k, v in counts.items()}


if __name__ == "__main__":
    print(json.dumps(summarize(json.loads(_FILE.read_bytes())), sort_keys=True, indent=2))
