"""Present identical handoff evidence with a controlled source label contrast."""

from __future__ import annotations

import argparse
import json
import random
from pathlib import Path

from scripts import catalog_recheck_trial as previous
from scripts import log_source_claims as source
from scripts.harness_probe import load_cases
from scripts.harness_session import digest, encode, safe
from scripts.harness_transfer import pairwise
from scripts.p0_step_trial import seal
from scripts.redecision import histories
from triage import log_preview, tool_evidence

SEED = 2026122843
SELECTED = {
    "FL02-r2": (7, 26),
    "FL03-r1": (11, 13),
    "FL05-r1": (10, 19),
    "FL06-r1": (5, 12),
    "FL07-r2": (12, 9),
    "FL09-r2": (12, 14),
    "FL10-r1": (8, 15),
}
ARMS = "ABC"


def choose(h):
    messages = {m["tool_call_id"]: m for m in h if m["role"] == "tool"}
    requests = [
        q for m in h if m["role"] == "assistant" for q in m.get("tool_calls") or []
    ]
    longest = [(0, 0), (0, 0)]
    for n, call in enumerate(requests, 1):
        if call["function"]["name"] != source.LOG:
            continue
        reply = messages[call["id"]]
        if source.compare(call, reply) != "equal":
            continue
        name = json.loads(call["function"]["arguments"])["pod_name"]
        k = 0 if name.startswith("frontend-") else 1
        length = len(reply["content"])
        if longest[k][0] < length <= (66000, 15000)[k]:
            longest[k] = (length, n)
    return tuple(
        (n, messages[requests[n - 1]["id"]]["content"]) for _, n in longest if n
    )


def materials():
    data = load_cases(SELECTED)
    history = {c: h for c, h, _ in histories() if c in SELECTED}
    out = []
    for case, expected in SELECTED.items():
        if case in previous.CASES or case.startswith("FL04"):
            raise ValueError("study overlap")
        view, raw = data[case]
        pages = choose(history[case])
        if tuple(n for n, _ in pages) != expected or any(
            raw[n - 1] != page for n, page in pages
        ):
            raise ValueError("changed issue position or archive")
        question = view["question"]
        part = question[question.index("命名空间 boutique") :].split("\n\n", 1)[0]
        if "监控看到" not in part or "请排查" in part:
            raise ValueError("ticket boundary")
        out.append(
            {
                "工单": part,
                "前班报告": view["report"],
                "两份回包": [p for _, p in pages],
            }
        )
    return out


def values(page):
    if not page.startswith(tool_evidence._ECHO):
        raise ValueError("missing query")
    q = json.JSONDecoder().raw_decode(page, len(tool_evidence._ECHO))[0]
    result = source.labels(page)
    if not result:
        raise ValueError("unavailable source pair")
    return (q["pod_name"], q["namespace"]), result


def change(page):
    request, reported = values(page)
    if request != reported or not request[0].startswith("frontend-"):
        raise ValueError("not an eligible primary log")
    name = request[0]
    other = name[:-1] + ("a" if name[-1] != "a" else "b")
    body, footer = log_preview.split_output(page)
    new = body + footer.replace("- Pod: " + name + "\n", "- Pod: " + other + "\n", 1)
    if (
        values(new) != (request, (other, request[1]))
        or sum(x != y for x, y in zip(page, new, strict=True)) != 1
    ):
        raise ValueError("control not isolated")
    return new


def prompt(item, copy, arm):
    if type(copy) is not bool or arm not in tuple(ARMS):
        raise ValueError("invalid condition")
    front, second = item["两份回包"]
    pair = [change(front) if copy else front, second]
    card = (
        previous.TASK
        + "\n"
        + encode({**item, "两份回包": pair})
        + "\n参考资料\n"
        + previous.NOTES[0]
    )
    notes = []
    for page in pair:
        sent, footer = values(page)
        if encode(page) not in card or any(v not in card for v in sent + footer):
            raise ValueError("incomplete input")
        row = {
            "查询回显": dict(zip(source.FIELDS, sent, strict=True)),
            "页脚": dict(zip(source.FIELDS, footer, strict=True)),
        }
        if arm == "C":
            row["程序逐字段文字比对"] = {
                k: "相同" if a == b else "不同"
                for k, a, b in zip(source.FIELDS, sent, footer, strict=True)
            }
        notes.append(row)
    if arm != "A":
        card += "\n按回包顺序摘录\n" + encode(notes)
    if arm == "C":
        card += "\n这里只核对两处文字，不能证明是同一运行实例。"
    safe(card)
    return card


def schedule():
    jobs = []
    rng = random.Random(SEED)
    for rep in (1, 2):
        block = [
            (rep, i, variant, arm)
            for i in range(len(SELECTED))
            for variant in (False, True)
            for arm in ARMS
        ]
        rng.shuffle(block)
        jobs.extend(block)
    return jobs


def blind_slots():
    order = list(range(len(schedule())))
    random.Random(SEED + 1).shuffle(order)
    return order


def execute(root, audit=True):
    data = materials()
    jobs = schedule()
    texts = [prompt(data[i], x, a) for _, i, x, a in jobs]
    if not audit:
        root.mkdir(parents=True, exist_ok=True)
    manifest = {
        "jobs": [list(j) for j in jobs],
        "shape": previous.SHAPE,
        "prompts": [digest(t) for t in texts],
        "sources": {
            f.name: digest(f.read_text(encoding="utf8"))
            for f in (Path(__file__), Path(previous.__file__), Path(source.__file__))
        },
    }
    seal(root / "plan.json", manifest, audit)

    def one(n):
        return previous.step(root / f"slot-{n:02}", texts[n], audit)

    rows = []
    for i in range(2):
        block = pairwise(one, range(i * 42, (i + 1) * 42))
        rows.extend(block)
        seal(root / f"batch-{i + 1}.json", block, audit)
        if not audit:
            print(
                i + 1,
                len(block),
                sum(r["given"] is not None for r in block),
                flush=True,
            )
    blind = [
        {"id": n, "answer": rows[slot]["given"]}
        for n, slot in enumerate(blind_slots(), 1)
    ]
    for start in range(0, len(blind), 12):
        seal(root / f"read-{start // 12 + 1}.json", blind[start : start + 12], audit)
    return rows


def main():
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("root", type=Path)
    cli.add_argument(
        "--run", action="store_true", help="authorize 84 fixed-input Sol high sessions"
    )
    args = cli.parse_args()
    if args.root.resolve().is_relative_to(Path(__file__).resolve().parents[1]):
        cli.error("use a private folder outside the repository")
    print(sum(r["usage"]["tokens"] for r in execute(args.root, not args.run)))


if __name__ == "__main__":
    main()
