"""Cross-incident learning: turn the investigations of the learning scenarios (BH..) into SOP entries.

  python boutique/reflect.py --mode B --runs results/holmes_loop/loop-v2 --out holmes/skills/xinc-B
  python boutique/reflect.py --mode C --runs results/holmes_loop/loop-v2 --out holmes/skills/xinc-C
  python boutique/reflect.py --mode D --runs results/holmes_loop/loop-v2 --fixes results/fix_records/fix-v1 --out holmes/skills/xinc-D

All modes start from the same SOPs (--base, default svc-sop-v0), use the same model, make one call per incident in the
same order, and never see the real cause or whether the investigation was right. They differ only in the material
(C and D get the same "only what the numbers support" rule, because both have numbers; B has none):
  B  what a one-shot diagnosis leaves behind: the first round's findings, conclusion and proposed fix.
  C  the whole fix-and-verify record: every round's conclusion, the numbers it expected, the actions that were run,
     what users saw afterwards, and whether the round was kept or rolled back.
  D  the one-shot diagnosis of B, plus what the on-call engineer then did (scripts/fix_records.py): each operation as
     it was run and the user-side numbers after it. No reason is given; the engineer may have done something else than
     the agent proposed. This is what production leaves behind when the agent is read-only and people do the fixing.
     (The diagnosis and the fix come from two injections of the same scenario; the incident header uses the fix run's numbers.)
The model does not rewrite SOPs. It returns a few entry-level changes (add / modify / remove) that this program applies
to an "经验条目" section, so one bad reflection cannot wipe or bloat a whole document, and every entry names its source.
"""
from __future__ import annotations

import argparse
import json
import os
import re
import sys
from contextlib import nullcontext
from pathlib import Path

import yaml

REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO))
sys.path.insert(0, str(REPO / "experiments" / "cloudopsbench"))

from triage import (
    holmes_io,
    reflection_input,
    reflection_store,
    remediate,
    repair_evidence,
    repair_plan,
    sop_library,
)
from triage.sop_library import (
    ASK_TEXT,
    END,
    MAX_CHANGES,
    MAX_TEXT,
    SECTION,
    apply,
    items_of,
    split,
    with_items,
)

# Entry helpers are also shared with scripts/admission.py and older callers.
__all__ = ["END", "MAX_TEXT", "SECTION", "apply", "items_of", "main", "material", "replay", "split", "with_items"]

COMMON = ("你维护一套按服务组织的排查 SOP，值班的排障 agent 排查时会读它。下面是一次故障的排查记录。"
          "从中提炼以后排查同类问题能直接用上的经验，写成条目加入 SOP。\n规则：\n"
          "1. 每条写清“看到什么现象 → 怎么判断、下一步查什么”，具体到可以照做；不要写这次故障里的 Pod 名、IP、时间。\n"
          "2. 对整个系统都适用的经验写进 boutique-triage-overview；只和某个服务有关的写进那个服务的 SOP。\n"
          "3. 已有条目能覆盖的，就修改那一条，不要新增重复的；发现已有条目和这次的记录矛盾，可以修改或删除它。\n"
          f"4. 最多 {MAX_CHANGES} 处改动，每条不超过 {ASK_TEXT} 字；没有值得写的就让 changes 为空。\n")
RULE = (
    "只把观测直接支持的变化写成【已证实】，并标明相对于哪一步。"
    "有直接反例时用【已排除】并写明被反驳的具体说法。其余用【未解决】并说明缺少什么证据。"
    "数字未变不能单独排除某个原因。执行失败、未执行、配置未变、观察缺失或撤销后恢复都不能证明原动作有效。"
    "一组操作共同验证时不能给其中某一项单独记功。不要从先后顺序推断服务内部根因。每条以这三个标记之一开头。\n"
)
VERIFIED = "5. 逐步对照预期、操作前后、重测与撤销后的用户侧情况。优先使用逐项验证记录。旧版只有整轮汇总时只讨论整轮。" + RULE
ENGINEER = ("5. 区分 agent 的一次性只读诊断与值班工程师独立执行的步骤。工程师没有写原因，实际操作也可能与建议不同。"
            "按工程师的操作与观察顺序复核原诊断。" + RULE)
# --method (2026-11-22): ask for the way of judging instead of this incident's finding. Entries written without it name
# the fault's own numbers and objects ("约 200ms", "到节点查 veth 的 tc 规则") and only fit the same fault again.
METHOD = ("6. 条目要写成换一个服务、换一种故障也能照做的判断方法：看哪几样证据、拿什么和什么比较、什么结果支持哪种解释、怎样排除另一种解释。"
          "不要把这次测到的具体数值（例如多少毫秒、百分之几）、具体的服务组合写成判断条件；"
          "这次的情况最多放在条目末尾做一句例子。一条经验如果只在“同一个服务出同一个故障”时才用得上，就不要写。\n")
# --scope (2026-11-22, docs/RESEARCH-admission.md): every entry states when it applies and when it does not. The --method
# libraries still steer "slow" towards the network ("先查 tc，不要先查 CPU limit"), because every slow learning incident
# was a network fault; an entry that names the evidence it rests on and the evidence that would speak against it can be
# skipped by the reader when that evidence is absent. Also keeps the lab's own word for the fault out of the entries.
SCOPE = ("7. 每条经验都要写清适用范围，用下面的固定结构：“适用：<看到哪些可以查到的证据时才用这一条>。不适用：<看到什么证据时不要用这一条，应该改查什么>。做法：<怎么判断>。”"
         "适用和不适用的条件必须是排查时能实际查到的东西（日志里的字段、事件、配置项、指标），不能是“当问题是 X 时”这种要先知道答案才能判断的条件。"
         "这次的记录只说明这一种情况；同样的现象可能有别的原因（例如变慢可以来自网络、CPU 限流、应用自身、下游排队），"
         "不要因为这一次是某种原因，就把这种现象直接指向这种原因，更不要写“先查 A，不要先查 B”，除非记录里有证据说明 B 已经被排除。\n"
         "8. 把故障当作生产环境里自然发生的事来写：不要用“注入”“被注入”这类说法，也不要假设故障是谁故意加上去的。\n")
OUTPUT = ('只输出 JSON：{"lesson": "<这次最值得记住的一两句话>", "changes": [{"op": "add", "sop": "<skill 名>", "text": "<条目>"}, '
          '{"op": "modify", "sop": "<skill 名>", "id": "E<编号>", "text": "<新的条目>"}, {"op": "remove", "sop": "<skill 名>", "id": "E<编号>"}]}')


_STOP = "agent 本轮没有申请操作。用户侧尚未达到恢复标准。"
# Only for checking an already committed pre-revision prompt, never for a new request.
_LEGACY_STOP = "agent 认为现有操作修不了，不再申请操作；用户侧没有恢复。"


def material(record: dict, symptom: str, mode: str, cap: int = 3500, fix: dict | None = None) -> str:
    """The incident as the reflecting model sees it. B stops where a one-shot diagnosis stops; D adds the engineer's fix."""
    repair_plan.check(record, first_only=mode in ("B", "D"))
    before = fix["before"] if mode == "D" else record["before"]
    verified = mode == "C" and (
        "observation_revision" in before or "verification" in record or any("trials" in r for r in record["rounds"])
        or any("observation_revision" in (r.get("observation") or {}) for r in record["rounds"])
    )
    if verified and record.get("verification") not in ("batch", "per_action"):
        raise ValueError("unknown verification mode")
    current = before
    head = f"## 这次故障\n用户反馈：{symptom}\n监控看到的用户侧情况：{remediate.describe(before, checkout=verified or mode == 'D')}\n"
    rounds = record["rounds"][:1] if mode in ("B", "D") else record["rounds"]
    parts = []
    for index, r in enumerate(rounds, 1):
        if verified and (
            type(r.get("round")) is not int or r["round"] != index or r.get("error")
            or current.get("resolved")
        ):
            raise ValueError("invalid verification sequence")
        plan = r.get("plan") or {}
        block = [{"B": "### 排查", "C": f"### 第 {r['round']} 轮", "D": "### agent 的一次性诊断（只读，没有验证）"}[mode], f"agent 的分析（节选）：\n{(r.get('answer') or '')[:cap]}",
                 f"结论：{json.dumps(plan.get('root_causes'), ensure_ascii=False)}", f"说明：{plan.get('explanation')}"]
        if mode in ("B", "D"):
            # Only the plan was available at diagnosis time. Executed commands
            # and their status belong exclusively to the verified branch.
            acts = [json.dumps(a, ensure_ascii=False) for a in plan.get("actions") or []]
            block.append("建议的修复：" + ("；".join(acts) or "（无）"))
        elif verified:
            block.append(f"预期　{plan.get('expect') or '（没有写）'}")
            if "trials" in r or plan.get("actions") or r.get("actions"):
                evidence, current = repair_evidence.verified_round(r, current, record["verification"])
                block.extend(evidence)
            else:
                block.append("本轮没有申请操作。")
        else:
            ran = "\n".join(f"  {json.dumps(a['action'], ensure_ascii=False)} -> {a['result'][:160]}" for a in r.get("actions") or []) or "  （没有申请任何操作）"
            block += [f"预期：{plan.get('expect') or '（没有写）'}", f"执行的操作及结果：\n{ran}"]
            if r.get("observation"):
                kept = {True: "用户侧有好转，改动保留。", False: "用户侧没有好转，改动已撤销。", None: ""}[r.get("kept")]
                block.append(f"执行后用户侧情况：{remediate.describe(r['observation'])} {kept}")
        parts.append("\n".join(block))
    tail = ""
    if mode == "C":
        if verified:
            repair_evidence.check_outcome(record, current)
        tail = "\n\n### 结局\n" + {"resolved": "用户侧已恢复正常。",
                                 "resolved_without_verified_fix": "用户侧已达到恢复标准，本次没有验证有效的修复。",
                                 "agent_stopped": _STOP,
                                 "rounds_exhausted": "轮数用完，用户侧没有恢复。"}.get(record.get("outcome"), f"结束状态：{record.get('outcome')}")
    if mode == "D":
        ops = repair_evidence.engineer_steps(fix)
        tail = ("\n\n### 值班工程师实际做的操作（按时间顺序，每一步之后都重新看了用户侧）\n" + "\n".join(ops) +
                "\n\n### 结局\n" + ("用户侧已恢复正常。" if fix.get("resolved") else "全部操作做完后，用户侧没有完全恢复。"))
    return head + "\n\n" + "\n\n".join(parts) + tail


def library_view(heads: dict, lib: dict) -> str:
    out = ["## 现有 SOP 及其经验条目"]
    for name, items in lib.items():
        desc = (yaml.safe_load(heads[name]) or {}).get("description", "")
        out.append(f"【{name}】{desc[:120]}")
        out += [f"  - [{i}]（{src}）{text}" for i, src, text in items] or ["  （还没有经验条目）"]
    return "\n".join(out)


def replay(out: Path, base: Path) -> None:
    """Rebuild under the output lock without changing the original log."""
    with reflection_store.exclusive(base, out):
        log = sop_library.read_log(out, required=True)
        original = sop_library.documents(base)
        docs, lib = sop_library.rebuild(original, log)
        archive = reflection_store.publish_tree(base, out, lambda stage: sop_library.write(stage, original, docs))
    texts = [t for v in lib.values() for _, _, t in v]
    print(f"{out.name}: {len(texts)} entries, longest {max(map(len, texts), default=0)} characters")
    if archive:
        print(f"Previous library retained at {archive}")


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--mode", choices=["B", "C", "D"])
    ap.add_argument("--runs", default="", help="directory with <id>.json records written by scripts/holmes_loop.py")
    ap.add_argument("--fixes", default="", help="mode D: directory with <id>.json records written by scripts/fix_records.py")
    ap.add_argument("--out", required=True, help="skill directory to write, e.g. holmes/skills/xinc-C")
    ap.add_argument("--base", default="holmes/skills/svc-sop-v0")
    ap.add_argument("--ids", default=",".join(f"BH{i:02d}" for i in range(1, 16)))
    ap.add_argument("--dry", action="store_true", help="print the first incident's prompt and stop (no model call)")
    ap.add_argument("--check", action="store_true", help="verify the existing library against its log without writing or calling a model")
    ap.add_argument("--replay", action="store_true", help="rebuild --out from --base and the existing log (no model call)")
    ap.add_argument("--method", action="store_true", help="add the rule that entries describe a transferable way of judging, not this incident's finding")
    ap.add_argument("--scope", action="store_true", help="add the rules that every entry states when it applies and when it does not, and does not call the fault injected")
    ap.add_argument("--external", default="", help="directory for a model that is called from outside this program: the next incident's prompt is written to "
                    "<dir>/<id>.prompt.md and the program stops; put the reply in <dir>/<id>.response.json and run again")
    ap.add_argument("--writer", default="", help="--external: name of the model that writes the replies (for the log)")
    args = ap.parse_args()
    if sum((args.check, args.replay, args.dry)) > 1:
        ap.error("choose only one of --check, --replay and --dry")
    try:
        out, base = REPO / args.out, REPO / args.base
        if args.check:
            reflection_store.validate_trees(base, out)
            log = sop_library.read_log(out, required=True)
            _, docs, lib = sop_library.resume(base, out, log)
            if not out.exists():
                raise ValueError("missing SOP directory")
            print(f"{out.name}: verified {len(log)} incidents, {sum(len(row['changes']) for row in log)} changes, "
                  f"{len(docs)} SOPs, {sum(map(len, lib.values()))} entries")
            return
        if args.replay:
            return replay(out, base)
        with nullcontext() if args.dry else reflection_store.exclusive(base, out):
            learn(args, out, base)
    except (OSError, ValueError, RecursionError, yaml.YAMLError) as exc:
        if type(exc) is ValueError:
            raise SystemExit(f"reflection stopped: {exc}") from None
        raise SystemExit("reflection data unavailable or malformed, check the output and log before retrying") from None


def learn(args, out: Path, base: Path) -> None:
    runs = REPO / args.runs
    scenarios = {}
    for filename in ("boutique_hard.yaml", "boutique_v2.yaml"):
        path = REPO / "scenarios" / filename
        if path.exists():
            for scenario in yaml.safe_load(path.read_text(encoding="utf-8"))["scenarios"]:
                if scenario["id"] in scenarios:
                    raise ValueError("duplicate scenario in input banks")
                scenarios[scenario["id"]] = scenario
    if args.mode is None:
        raise SystemExit("expected --mode")
    system = COMMON + {"B": "", "C": VERIFIED, "D": ENGINEER}[args.mode] + (METHOD if args.method else "") + (SCOPE if args.scope else "") + OUTPUT
    if args.mode == "D" and not args.fixes:
        raise SystemExit("--mode D needs --fixes")
    ids = args.ids.split(",")
    if not args.runs or len(ids) != len(set(ids)):
        raise SystemExit("expected --mode, --runs and distinct learning IDs")
    if any(not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_-]*", i) or scenarios.get(i, {}).get("pool") != "learn" for i in ids):
        raise SystemExit("expected learning scenarios only")
    if args.external and any((REPO / args.external).resolve().is_relative_to(tree.resolve()) for tree in (base, out)):
        raise ValueError("keep the exchange outside the SOP trees")
    log = sop_library.read_log(out)
    writer = (args.writer or "external") if args.external else None
    if any(
        row.get("mode") != args.mode
        or row.get("method_rule", False) is not args.method
        or row.get("scope_rule", False) is not args.scope
        or (not args.dry and row.get("writer") != writer)
        for row in log
    ):
        raise ValueError("reflection mode, rules or writer differ from the log")
    pending = [i for i in ids if not any(e["scenario"] == i for e in log)]
    origin = sop_library.digest([
        os.path.normcase(str(runs.resolve())),
        os.path.normcase(str((REPO / args.fixes).resolve())) if args.mode == "D" else None,
        system,
    ])
    if any(row.get("origin_sha256", origin) != origin for row in log):
        raise ValueError("reflection source or system prompt differs from the log")
    if any(scenarios.get(r["scenario"], {}).get("pool") != "learn" for r in log):
        raise ValueError("log contains a non-learning scenario")
    fixes = {}
    if args.mode == "D":
        for sid in dict.fromkeys([*(r["scenario"] for r in log if "prompt_sha256" in r), *pending]):
            try:
                fix = holmes_io.read_response(REPO / args.fixes / f"{sid}.json")
            except (OSError, ValueError, RecursionError):
                raise SystemExit(f"{sid}: unreadable fix record") from None
            if not repair_evidence.complete_fix(fix, sid):
                raise SystemExit(f"{sid}: the fix record is incomplete or inconsistent")
            fixes[sid] = fix
    if args.dry:
        reflection_store.validate_trees(base, out)

    def prompt(sid, docs, items, *, check_legacy=False):
        try:
            record = holmes_io.read_response(runs / f"{sid}.json")
            rounds = record.get("rounds")
            if record.get("scenario", sid) != sid or not isinstance(rounds, list):
                raise ValueError("mismatched diagnosis")
            if not rounds and record.get("outcome") == "resolved_without_verified_fix":
                repair_plan.check(record)
                repair_evidence.check_outcome(record, record["before"])
                return None
            if not rounds or holmes_io.outcome_problem(record) or not all(
                isinstance(r, dict) and not holmes_io.outcome_problem(r) and not r.get("plan_error")
                and isinstance(r.get("plan"), dict) and isinstance(r["plan"].get("actions"), list)
                for r in (rounds if args.mode == "C" else rounds[:1])
            ):
                raise ValueError("incomplete diagnosis")
            heads = {n: h for n, (h, _) in docs.items()}
            incident = material(record, scenarios[sid]["symptom"], args.mode, fix=fixes.get(sid))
            if check_legacy and args.mode == "C" and record.get("outcome") == "agent_stopped":
                if not incident.endswith(_STOP):
                    raise ValueError("unexpected terminal text")
                incident = incident.removesuffix(_STOP) + _LEGACY_STOP
            user = library_view(heads, items) + "\n\n" + incident
            user.encode("utf-8")
            return user
        except (OSError, ValueError, KeyError, TypeError, AttributeError, RecursionError):
            raise SystemExit(f"{sid}: missing SOPs or incomplete diagnosis") from None

    def check_prompt(row, docs, items):
        previous = prompt(row["scenario"], docs, items, check_legacy="material_revision" not in row)
        if previous is None or row["prompt_sha256"] != sop_library.digest([system, previous]):
            raise ValueError("historical prompt differs from the log")

    original, docs, lib = sop_library.resume(base, out, log, check_prompt=check_prompt)
    client = None
    provider = sop_library.digest(["external", writer])
    for sid in pending:
        user = prompt(sid, docs, lib)
        if user is None:
            print(f"SKIP {sid}: already recovered before diagnosis")
            continue
        if args.dry:
            print(system, "\n\n", user)
            return
        if args.external:
            try:
                if any(row.get("provider_sha256", provider) != provider for row in log):
                    raise ValueError("external writer differs from the log")
                t = reflection_input.external_reply(REPO / args.external, sid, system, user, writer=writer)
            except (OSError, ValueError) as exc:
                raise SystemExit(f"{sid}: {exc}") from None
            r = None
            if t is None:
                print(f"WAITING {sid}: prompt written to {args.external}/{sid}.prompt.md; reply expected in {args.external}/{sid}.response.json", flush=True)
                return
        else:
            if client is None:
                import make_experience as me
                from openai import OpenAI
                env = me.dotenv()
                model = env.get("LLM_MODEL", "deepseek-flash")
                url = env.get("LLM_BASE_URL", "https://api.deepseek.com").rstrip("/") + "/v1"
                provider = sop_library.digest(["api", model, url])
                if any(row.get("provider_sha256", provider) != provider for row in log):
                    raise ValueError("model or endpoint differs from the log")
                client = OpenAI(max_retries=0, api_key=env["LLM_API_KEY"], base_url=url)
            r = client.chat.completions.create(model=model, temperature=0, max_tokens=20000,
                                               messages=[{"role": "system", "content": system}, {"role": "user", "content": user}])
            try:
                t = reflection_input.completed_reply(r)
            except ValueError:
                raise SystemExit(f"{sid}: incomplete model reply") from None
        try:
            data = reflection_input.parse_changes(t)
        except ValueError:
            raise SystemExit(f"{sid}: invalid reflection response") from None
        applied = apply(lib, data["changes"], sid)
        updated = sop_library.render(original, lib)
        # the real cause is logged for the later comparison; it is never part of a prompt
        entry = {"scenario": sid, "mode": args.mode, "lesson": data.get("lesson"), "changes": applied,
                 "prompt_chars": len(user), "tokens": getattr(getattr(r, "usage", None), "total_tokens", None),
                 "origin_sha256": origin, "provider_sha256": provider,
                 "writer": writer, "method_rule": args.method, "scope_rule": args.scope,
                 "prior_sha256": sop_library.digest(docs), "sop_sha256": sop_library.digest(updated),
                 "prompt_sha256": sop_library.digest([system, user]),
                 "entries_total": sum(len(v) for v in lib.values()),
                 "truth": (scenarios[sid].get("answer") or {}).get("explanation")}
        if args.mode == "C":
            entry["material_revision"] = sop_library.OUTCOME_REVISION
        sop_library.publish(base, out, log, entry, docs, updated)
        docs = updated
        print(json.dumps({k: entry[k] for k in ("scenario", "lesson", "entries_total")}, ensure_ascii=False), flush=True)
        for a in applied:
            print("   ", "ok " if a["applied"] else "SKIP", json.dumps(a["change"], ensure_ascii=False)[:260], a.get("why", ""), flush=True)


if __name__ == "__main__":
    main()
