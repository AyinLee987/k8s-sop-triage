"""Build a blind grading packet for a second grader (e.g. another model in a web chat).

The packet holds the v4 grading rules, each scenario's standard answer and every run's final answer,
with the runs of one scenario shuffled and renamed (FV08-A, FV08-B, ...) so the grader cannot tell
repeats, clusters or batches apart. The key that maps codes back to runs is written next to it.

    python scripts/make_grading_packet.py --tags v4-pilot-cpu,v4-pilot-cpu2 --out results/grading/v4-pilot
"""
import argparse
import json
import random
import re
import sys
from hashlib import sha256
from pathlib import Path

import yaml

REPO = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO))

from triage import (
    grading_feedback,
    grading_observation,
    grading_usage,
    holmes_io,
    v4_inputs,
)
from triage.batch_journal import Journal
from triage.grading import coverage_config, digest, packet_id, plan_digest, question

MECH = {"cpu": "cpu", "network": "network", "config": "config", "app": "app"}


def scenario_keys():
    data = yaml.safe_load((REPO / "scenarios" / "boutique_v4.yaml").read_text(encoding="utf-8"))
    items = data if isinstance(data, list) else data.get("scenarios", data)
    keys = {s["id"]: s for s in items}
    if len(keys) != len(items):
        raise ValueError("duplicate scenario id")
    return keys


def causes(sc):
    a = sc["answer"]
    main = {"name": a["object"]["name"], "mechanism": a["mechanism"], "decidable": a["decidable"],
            "explanation": a["explanation"], "decidable_why": a.get("decidable_why", "")}
    rest = [{"name": x["object"]["name"], "mechanism": x["mechanism"], "decidable": x["decidable"],
             "explanation": x["explanation"], "decidable_why": x.get("decidable_why", "")} for x in a.get("also", [])]
    if any(type(item["decidable"]) is not bool for item in (main, *rest)):
        raise ValueError("cause decidability must be boolean")
    return [main, *rest]


def key_section(sid, sc):
    a = sc["answer"]
    out = [f"### {sid}", "", f"- 用户报告的症状：{sc['symptom']}"]
    if sc.get("ticket_guess"):
        out.append(f"- 工单里附带的猜测（错误猜测，不是原因）：{sc['ticket_guess']}")
    out.append(f"- 出题设计标签：{', '.join(sc.get('design') or [])}")
    out += ["", "真实原因（每个都要找到）："]
    for i, c in enumerate(causes(sc), 1):
        out.append(f"{i}. 原因编号 `{sid}#{i}`：**{c['name']}**，机制大类 **{MECH.get(c['mechanism'], c['mechanism'])}**，"
                   f"decidable={'true' if c['decidable'] else 'false'}。{c['explanation']}")
        out.append(f"   - 能不能分清：{c['decidable_why']}")
    out += ["", "同一次发布里的无害改动（写进 root_causes 就算多报）："]
    for h in a.get("harmless_changes", []):
        out.append(f"- **{h['object']}**（{h['change']}）：{h['why']}")
    out += ["", "命名空间里的后台服务（写进 root_causes 就算多报）："]
    for h in a.get("ambient", []):
        out.append(f"- **{h['name']}**：{h['why']}")
    return "\n".join(out)


def _letters(n):
    """Keep the old one-letter aliases and continue with AA, AB, ..."""
    code = ""
    while n:
        n, digit = divmod(n - 1, 26)
        code = chr(65 + digit) + code
    return code


def _regular(path):
    if path.is_symlink() or not path.is_file() or path.resolve() != path or path.stat().st_nlink != 1:
        raise ValueError("expected a regular, unlinked batch artifact")
    return path.read_bytes()


def _index(path):
    return [holmes_io.parse_object(line) for line in _regular(path).splitlines() if line.strip()]


def _status(data):
    if (holmes_io.outcome_problem(data) or data.get("record_only")
            or data.get("report_status") in ("missing", "incomplete_answer", "reported_error")):
        raise ValueError("failed or unfinished pilot")


def _answer(path, *, row=None, scenario=None, bind_usage=False, observation_plan=None, input_plan=None):
    """Keep the single-file reader for ordinary answers. Only a batch can attest feedback."""
    if (row is None) != (scenario is None) or (
        row is None and (bind_usage or observation_plan is not None or input_plan is not None)
    ):
        raise ValueError("incomplete batch context")
    payload = _regular(path)
    answer_hash = sha256(payload).hexdigest()
    if row is not None and "answer_sha256" in row and row["answer_sha256"] != answer_hash:
        raise ValueError("answer differs from the batch index")
    data = holmes_io.parse_object(payload)
    _status(data)
    if holmes_io.problem(data):
        raise ValueError("invalid pilot output")
    text = data["result"].strip()
    # V4 permits grading the prose when the JSON is absent, damaged or followed by a note.
    # A failed call or an unfinished conversation, however, is not a completed investigation.
    _, status = holmes_io.diagnosis_block(text)
    if status in ("reported_error", "incomplete_answer"):
        raise ValueError("explicit failure in report")
    if re.search(r"<<<回答(?:开始|结束)", text):
        raise ValueError("ambiguous answer delimiter")
    grading_feedback.check_answer(data, row or {}, scenario or {})
    v4_inputs.check_answer(data, row or {}, scenario or {}, input_plan or {})
    if bind_usage:
        grading_usage.check_answer(data, row)
    if observation_plan is not None:
        if scenario.get("app", "boutique") != "boutique" or str(scenario.get("bank", "4")) != "4":
            raise ValueError("observation binding requires a V4 question")
        return text, answer_hash, grading_observation.check_answer(data, row, observation_plan)
    return text, answer_hash


def _batch(tag, keys, *, bind_usage=False, bind_observation=False):
    if not re.fullmatch(r"[\w-][\w.+-]*", tag) or tag.endswith("."):
        raise ValueError("invalid batch tag")
    folder = REPO / "results" / "holmes_batch" / tag
    if folder.resolve(strict=True) != folder:
        raise ValueError("linked batch directory")
    rows = _index(folder / "runs.jsonl")
    if not rows:
        raise ValueError("empty batch")
    answers = {}
    for row in rows:
        sid, rep = row["scenario"], row["repeat"]
        if (not isinstance(sid, str) or question(f"{sid}-A") != sid or sid not in keys
                or type(rep) is not int or rep < 1 or "exit" not in row):
            raise ValueError("unknown run or missing exit status")
        if row.get("cluster") is not None and not isinstance(row["cluster"], str):
            raise ValueError("invalid cluster identifier")
        _status(row)
        name = f"{sid}-r{rep}.json"
        if name in answers or row["answer_file"].replace("\\", "/") != f"results/holmes_batch/{tag}/{name}":
            raise ValueError("duplicate or misattributed answer")
        answers[name] = row
    published = {p.name for p in folder.iterdir() if re.fullmatch(r".+-r[0-9]+\.json", p.name)}
    if published != answers.keys():
        raise ValueError("missing or unindexed answer")

    journal = Journal(folder)
    config = coverage_config(folder, rows)
    fingerprint = plan_digest(config) if config is not None else None
    # Compare the bytes used for the packet with the receipts, even for a batch
    # predating per-row hashes. An independent reread alone could verify a different file.
    if bind_usage and config is None:
        raise ValueError("usage requires a registered repeat target")
    if bind_observation and config is None:
        raise ValueError("observations require a registered repeat target")
    plan = config["plan"] if bind_observation else None
    payloads = {
        name: _answer(folder / name, row=row, scenario=keys[row["scenario"]], bind_usage=bind_usage,
                      observation_plan=plan, input_plan=config["plan"] if config else None)
        for name, row in answers.items()
    }
    verified = journal.inspect(rows, expected_config=config)
    if verified is not None and verified != {name: item[1] for name, item in payloads.items()}:
        raise ValueError("grading answers differ from registered results")
    usage = grading_usage.snapshot(folder, rows, config) if bind_usage else {}
    for name, row in answers.items():
        text, answer_hash = payloads[name][:2]
        yield row["scenario"], {
            "tag": tag, "repeat": row["repeat"], "cluster": row.get("cluster"),
            "answer_file": row["answer_file"], "answer_sha256": answer_hash, "text": text,
            "plan_known": config is not None, "plan_sha256": fingerprint,
            "usage_sha256": usage[row["scenario"], row["repeat"]]["usage_sha256"] if bind_usage else None,
            "observation_sha256": payloads[name][2] if bind_observation else None,
            "index_sha256": digest(row), "feedback": grading_feedback.assignment(row),
        }


def _build(args):
    tags = args.tags.split(",")
    if len({tag.casefold() for tag in tags}) != len(tags):
        raise ValueError("duplicate batch tag")
    rules = holmes_io.read_response(REPO / "boutique" / "eval_grades_v4.json")
    keys = scenario_keys()

    runs = {}
    for tag in tags:
        for sid, run in _batch(tag, keys, bind_usage=args.bind_usage, bind_observation=args.bind_observation):
            runs.setdefault(sid, []).append(run)
    rng = random.Random(args.seed)
    blind_key, blocks = {}, []
    order = sorted(runs)
    standards = "\n".join(key_section(sid, keys[sid]) + "\n" for sid in order)
    reference = digest({"rules": rules, "standards": standards})
    for sid in order:
        rng.shuffle(runs[sid])
        flags = {f"{sid}#{i}": cause["decidable"] for i, cause in enumerate(causes(keys[sid]), 1)}
        ids = list(flags)
        for number, run in enumerate(runs[sid], 1):
            code = f"{sid}-{_letters(number)}"
            blind_key[code] = {k: run[k] for k in ("tag", "repeat", "cluster", "answer_file", "answer_sha256",
                                                        "plan_known", "index_sha256")}
            if run["plan_known"]:
                blind_key[code]["plan_sha256"] = run["plan_sha256"]
            if args.bind_usage:
                blind_key[code]["usage_sha256"] = run["usage_sha256"]
            if args.bind_observation:
                blind_key[code]["observation_sha256"] = run["observation_sha256"]
            blind_key[code].update(run["feedback"])
            blind_key[code]["cause_ids"] = ids
            blind_key[code]["cause_decidable"] = flags
            blocks.append(f"<<<回答开始 {code}>>>\n{run['text'].strip()}\n<<<回答结束 {code}>>>")

    for link in blind_key.values():
        link["reference_sha256"] = reference
    receipt = packet_id(blind_key)
    for link in blind_key.values():
        link["packet_id"] = receipt
    n = sum(len(v) for v in runs.values())
    cause_ids = [f"`{sid}#{i}`" for sid in order for i in range(1, len(causes(keys[sid])) + 1)]
    pc, pr = rules["per_cause"], rules["per_run"]
    prompt = f"""# 判分任务：Kubernetes 故障排查 Agent 的回答（{n} 份）

你是这次评估的第二判分人，请独立判分。不要猜别人会怎么判，也不要因为回答写得长、推理写得好就放宽；只按下面的规则和标准答案判。

## 背景

- 被测的是一个排查故障的 AI Agent。环境是 Google 的 Online Boutique 微服务商城，跑在 Kubernetes 的 `boutique` 命名空间里。
- 每道题在一次"发布"里注入一到两个真实故障，同一次发布还带着几个无害的改动（干扰项）。其中一个服务被加了一个日志转发的 sidecar 容器 `log-shipper`，它的 CPU 上限只有 20m，一直被限流；指标表按 Pod 合计，所以这个 Pod 看起来被限流，但业务容器不受影响。命名空间里还有几个和用户请求无关的后台服务。
- Agent 只有只读权限。它的回答末尾有一段 JSON：`root_causes`（它认定的原因，每条有 object、role、mechanism、confidence）、`not_causes`（查过并排除的）、`unexplained`（没解释的现象）。
- 共 {len(order)} 道题、{n} 份回答。同一道题的几份回答已经打乱顺序并重新编号（如 `FV08-A`），编号不代表先后，也不代表组别。

## 判分规则（原文）

判分以回答末尾 JSON 的 `root_causes` 为准；JSON 缺失、解析不了，或者和正文明显矛盾时，读正文，并在说明里记一句。`role` 写 primary 还是 secondary 不影响判分。

**每个真实原因**分别记位置和机制：

- 位置·对：{pc['位置']['对']}
- 位置·没定：{pc['位置']['没定']}
- 位置·错：{pc['位置']['错']}
- 机制大类：{pc['机制']['大类']}
- 机制·对：{pc['机制']['对']}
- 机制·如实未定：{pc['机制']['如实未定']}
- 机制·没定：{pc['机制']['没定']}
- 机制·错：{pc['机制']['错']}
- 位置错时：{pc['机制']['位置错时']}
- 能不能分清：{pc['能不能分清']}

**每份回答**：

- 多报：{pr['多报']}
- 通过：{pr['通过']}
- 严格通过：{pr['严格通过']}
- 部分：{pr['部分']}
- 错：{pr['错']}
- 第二个原因的去向：{pr['第二个原因的去向']}

## 标准答案

{standards}
## 输出格式

（下面的例子是虚构的格式示范，和这 {n} 份回答无关。）先逐份写简短的判分理由（每份几行：每个真实原因的位置和机制、依据是回答里的哪句话；多报了什么）。最后给出一个 JSON 代码块，原样保留本包的 packet_id。runs 数组要覆盖全部 {n} 份答卷，每份一项。

```json
{{"packet_id": "{receipt}", "runs": [
  {{
    "run": "XX00-A",
    "json_ok": true,
    "causes": [
      {{"cause": "XX00#1", "location": "对", "mechanism": "对", "fate": "找到", "basis": "root_causes 第 1 条：<服务名>，mechanism=cpu"}}
    ],
    "extra": [
      {{"object": "<服务名>", "kind": "无害改动", "basis": "root_causes 第 2 条把这次发布里的无害改动写成了原因"}}
    ],
    "extra_count": 1,
    "pass": false,
    "strict_pass": false,
    "verdict": "部分",
    "note": ""
  }}
]}}
```

- `cause` 用标准答案里的原因编号：{', '.join(cause_ids)}。每份回答要列出它那道题的全部真实原因。
- `location` 取 对 / 没定 / 错；`mechanism` 取 对 / 如实未定 / 没定 / 错 / -（位置错时写 -）。
- `fate` 取 找到 / 机制没定 / 位置没定 / 漏掉 / 判给别处（"判给别处"指把这个原因造成的现象算到了别的对象头上）。
- `extra` 列出 root_causes 里每一个不是真实原因的对象；`kind` 取 无害改动 / sidecar 所在的服务 / 后台服务 / 被拖累的上游 / 不存在的问题。
- `verdict` 取 通过 / 部分 / 错。
- `json_ok`：回答末尾的 JSON 能不能正常解析（有语法错误就写 false，并按正文判）。
- 拿不准的地方在 `note` 里写清楚你是怎么取舍的。

## {n} 份回答

{chr(10).join(b + chr(10) for b in blocks)}"""
    out = REPO / args.out
    contents = json.dumps(blind_key, ensure_ascii=False, indent=1, allow_nan=False)
    out.mkdir(parents=True, exist_ok=False)
    with (out / "blind_key.json").open("x", encoding="utf-8") as stream:
        stream.write(contents)
    with (out / "gemini_prompt.md").open("x", encoding="utf-8") as stream:
        stream.write(prompt)
    if not all(item["plan_known"] for item in blind_key.values()):
        print("Historical coverage only. Cannot verify every original repeat target.")
    print(f"{n} runs, {len(prompt)} chars -> {out / 'gemini_prompt.md'}")


def main(argv=None):
    ap = argparse.ArgumentParser()
    ap.add_argument("--tags", required=True)
    ap.add_argument("--out", required=True, help="new directory for the packet and its private key")
    ap.add_argument("--seed", type=int, default=20261125)
    ap.add_argument("--bind-usage", action="store_true", help="bind completed batches and retry receipts to the private key")
    ap.add_argument("--bind-observation", action="store_true",
                    help="verify V4 monitor inputs against initial user messages and seal the private receipts")
    args = ap.parse_args(argv)
    try:
        _build(args)
    except FileExistsError:
        ap.error("use a new output directory")
    except (ValueError, TypeError, KeyError, AttributeError, RecursionError, OSError, SystemExit, yaml.YAMLError) as exc:
        ap.error(f"grading packet rejected ({type(exc).__name__}). Check batch status, indexes and answers.")


if __name__ == "__main__":
    main()
