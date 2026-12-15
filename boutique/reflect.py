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
import re
import shutil
import sys
from pathlib import Path

import yaml

REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO))
sys.path.insert(0, str(REPO / "experiments" / "cloudopsbench"))

from triage import holmes_io, reflection_input, remediate, repair_evidence  # noqa: E402

SECTION = "## 经验条目"
END = "<!-- 经验条目结束 -->"   # explicit end: whatever follows the section belongs to the original SOP
ITEM = re.compile(r"^- \[E(\d+)\]（(.*?)）(.*)$")
# The model is asked for 500 characters and often writes more (up to 754 in the first runs). Entries used to be cut at
# 500, mid-sentence, in more than half of the cases, usually losing the "what to do next" part. They are now kept whole
# up to MAX_TEXT. --replay rebuilds a library from its log with the current limits, without calling the model.
MAX_CHANGES, ASK_TEXT, MAX_TEXT = 3, 500, 800
LABEL = re.compile(r"^(\[E\d+\]\s*)?([（(]\s*(BH\d+|本次|[、，,~～\-–—\s])+[）)]\s*)?")   # an id or source the model repeated in front of its text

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


def split(text: str) -> tuple[str, str]:
    _, head, body = text.split("---\n", 2)
    return head, body.strip()


def items_of(body: str) -> list[tuple[str, str, str]]:
    """(id, source, text) of the entries in a SOP body."""
    out = []
    if SECTION in body:
        for line in body.split(SECTION, 1)[1].split(END, 1)[0].splitlines():
            m = ITEM.match(line.strip())
            if m:
                out.append((f"E{m.group(1)}", m.group(2), m.group(3).strip()))
    return out


def with_items(body: str, items: list[tuple[str, str, str]]) -> str:
    """The body with its entries section replaced. The section sits right under the title, where it is read first."""
    if SECTION in body:
        before, rest = body.split(SECTION, 1)
        if END not in rest:
            raise ValueError("entries section without its end marker")
        body = re.sub(r"\n{3,}", "\n\n", before.rstrip() + "\n\n" + rest.split(END, 1)[1].lstrip())
    if not items:
        return body.strip()
    lines = body.strip().split("\n")
    block = [SECTION, "", "以下条目来自过去的排查记录，括号里是来源。", ""] + [f"- [{i}]（{src}）{text}" for i, src, text in items] + ["", END, ""]
    at = 1 if lines and lines[0].startswith("# ") else 0
    return re.sub(r"\n{3,}", "\n\n", "\n".join(lines[:at] + [""] + block + lines[at:])).strip()


def apply(lib: dict[str, list], changes: list, source: str) -> list[dict]:
    """Apply the model's changes to {sop: [(id, source, text)]}; anything malformed is skipped and reported."""
    done = []
    # A reply may address only entries that existed in the prompt, once per SOP and ID.
    editable = {(name, i) for name, items in lib.items() for i, _, _ in items}
    for ch in (changes or [])[:MAX_CHANGES]:
        ch = ch if isinstance(ch, dict) else {}
        op, sop = ch.get("op"), ch.get("sop")
        raw = ch.get("text")
        text = LABEL.sub("", " ".join(raw.split()), count=1)[:MAX_TEXT] if isinstance(raw, str) else ""
        rec = {"change": ch, "applied": False}
        if not isinstance(sop, str) or sop not in lib:
            rec["why"] = f"unknown sop {sop!r}"
        elif op in ("add", "modify") and (SECTION in text or END in text or "\0" in text):
            rec["why"] = "reserved section marker or NUL"
        elif op == "add" and text:
            n = 1 + max([int(i[1:]) for i, _, _ in lib[sop]], default=0)
            lib[sop].append((f"E{n}", source, text))
            rec.update(applied=True, id=f"E{n}")
        elif op in ("modify", "remove"):
            key = (sop, ch.get("id"))
            idx = next((k for k, (i, _, _) in enumerate(lib[sop]) if i == ch.get("id")), None)
            if idx is None or key not in editable:
                rec["why"] = f"no entry {ch.get('id')!r} in {sop}"
            elif op == "remove":
                rec.update(applied=True, removed=lib[sop].pop(idx)[2])
            elif text:
                old = lib[sop][idx]
                lib[sop][idx] = (old[0], f"{old[1]}、{source}" if source not in old[1].split("、") else old[1], text)
                rec.update(applied=True, before=old[2])
            else:
                rec["why"] = "empty text"
        else:
            rec["why"] = f"unknown op {op!r} or empty text"
        if rec["applied"] and op in ("modify", "remove"):
            editable.remove(key)
        done.append(rec)
    for ch in (changes or [])[MAX_CHANGES:]:
        done.append({"change": ch, "applied": False, "why": f"more than {MAX_CHANGES} changes"})
    return done


def material(record: dict, symptom: str, mode: str, cap: int = 3500, fix: dict | None = None) -> str:
    """The incident as the reflecting model sees it. B stops where a one-shot diagnosis stops; D adds the engineer's fix."""
    before = fix["before"] if mode == "D" else record["before"]
    verified = mode == "C" and (
        "verification" in record or any("trials" in r for r in record["rounds"])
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
                                 "agent_stopped": "agent 认为现有操作修不了，不再申请操作；用户侧没有恢复。",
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
    """Apply the logged changes again, in order, to a fresh copy of the base SOPs. Same entries and ids as the run that
    wrote the log; only the limits of apply() differ. The log's own record of what was applied is left as it is."""
    log = json.loads(out.with_suffix(".log.json").read_text(encoding="utf-8"))
    shutil.rmtree(out)
    shutil.copytree(base, out)
    docs = {p.parent.name: split(p.read_text(encoding="utf-8")) for p in sorted(out.glob("*/SKILL.md"))}
    lib = {n: items_of(b) for n, (_, b) in docs.items()}
    for entry in log:
        apply(lib, [c["change"] for c in entry["changes"]], entry["scenario"])
    for name, (head, body) in docs.items():
        new = with_items(body, lib[name])
        if new != body:
            (out / name / "SKILL.md").write_text(f"---\n{head}---\n\n{new}\n", encoding="utf-8")
    texts = [t for v in lib.values() for _, _, t in v]
    print(f"{out.name}: {len(texts)} entries, longest {max(map(len, texts))} characters, {sum(len(t) >= MAX_TEXT for t in texts)} cut at {MAX_TEXT}")


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--mode", choices=["B", "C", "D"])
    ap.add_argument("--runs", default="", help="directory with <id>.json records written by scripts/holmes_loop.py")
    ap.add_argument("--fixes", default="", help="mode D: directory with <id>.json records written by scripts/fix_records.py")
    ap.add_argument("--out", required=True, help="skill directory to write, e.g. holmes/skills/xinc-C")
    ap.add_argument("--base", default="holmes/skills/svc-sop-v0")
    ap.add_argument("--ids", default=",".join(f"BH{i:02d}" for i in range(1, 16)))
    ap.add_argument("--dry", action="store_true", help="print the first incident's prompt and stop (no model call)")
    ap.add_argument("--replay", action="store_true", help="rebuild --out from --base and the existing log (no model call)")
    ap.add_argument("--method", action="store_true", help="add the rule that entries describe a transferable way of judging, not this incident's finding")
    ap.add_argument("--scope", action="store_true", help="add the rules that every entry states when it applies and when it does not, and does not call the fault injected")
    ap.add_argument("--external", default="", help="directory for a model that is called from outside this program: the next incident's prompt is written to "
                    "<dir>/<id>.prompt.md and the program stops; put the reply in <dir>/<id>.response.json and run again")
    ap.add_argument("--writer", default="", help="--external: name of the model that writes the replies (for the log)")
    args = ap.parse_args()
    if args.replay and args.dry:
        ap.error("--replay cannot be combined with --dry")
    if args.replay:
        return replay(REPO / args.out, REPO / args.base)
    runs, out, base = REPO / args.runs, REPO / args.out, REPO / args.base
    scenarios = {s["id"]: s for f in ("boutique_hard.yaml", "boutique_v2.yaml") if (REPO / "scenarios" / f).exists()
                 for s in yaml.safe_load((REPO / "scenarios" / f).read_text(encoding="utf-8"))["scenarios"]}
    log_path = out.with_suffix(".log.json")
    log = json.loads(log_path.read_text(encoding="utf-8")) if log_path.exists() else []
    root = out if out.exists() else base
    docs = {p.parent.name: split(p.read_text(encoding="utf-8")) for p in sorted(root.glob("*/SKILL.md"))}
    heads = {n: h for n, (h, _) in docs.items()}
    lib = {n: items_of(b) for n, (_, b) in docs.items()}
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
    client = None
    for sid in ids:
        if any(e["scenario"] == sid for e in log):
            continue
        fix = None
        if args.mode == "D":
            try:
                fix = holmes_io.read_response(REPO / args.fixes / f"{sid}.json")
            except (OSError, ValueError, RecursionError):
                raise SystemExit(f"{sid}: unreadable fix record") from None
            if not repair_evidence.complete_fix(fix, sid):
                raise SystemExit(f"{sid}: the fix record is incomplete or inconsistent")
        try:
            record = holmes_io.read_response(runs / f"{sid}.json")
            rounds = record.get("rounds")
            if record.get("scenario", sid) != sid or not isinstance(rounds, list):
                raise ValueError("mismatched diagnosis")
            if not rounds and record.get("outcome") == "resolved_without_verified_fix":
                repair_evidence.check_outcome(record, record["before"])
                print(f"SKIP {sid}: already recovered before diagnosis")
                continue
            if not rounds or not docs or holmes_io.outcome_problem(record) or not all(
                isinstance(r, dict) and not holmes_io.outcome_problem(r) and not r.get("plan_error")
                and isinstance(r.get("plan"), dict) and isinstance(r["plan"].get("actions"), list)
                for r in (rounds if args.mode == "C" else rounds[:1])
            ):
                raise ValueError("incomplete diagnosis")
            user = library_view(heads, lib) + "\n\n" + material(record, scenarios[sid]["symptom"], args.mode, fix=fix)
            user.encode("utf-8")
        except (OSError, ValueError, KeyError, TypeError, AttributeError, RecursionError):
            raise SystemExit(f"{sid}: missing SOPs or incomplete diagnosis") from None
        if args.dry:
            print(system, "\n\n", user)
            return
        if args.external:
            try:
                t = reflection_input.external_reply(REPO / args.external, sid, system, user)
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
                client = OpenAI(max_retries=0, api_key=env["LLM_API_KEY"], base_url=env.get("LLM_BASE_URL", "https://api.deepseek.com").rstrip("/") + "/v1")
            r = client.chat.completions.create(model=env.get("LLM_MODEL", "deepseek-flash"), temperature=0, max_tokens=20000,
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
        if not out.exists():
            shutil.copytree(base, out)
        for name, (head, body) in docs.items():
            new = with_items(body, lib[name])
            if new != body:
                docs[name] = (head, new)
                (out / name / "SKILL.md").write_text(f"---\n{head}---\n\n{new}\n", encoding="utf-8")
        # the real cause is logged for the later comparison; it is never part of a prompt
        entry = {"scenario": sid, "mode": args.mode, "lesson": data.get("lesson"), "changes": applied,
                 "prompt_chars": len(user), "tokens": getattr(getattr(r, "usage", None), "total_tokens", None),
                 **({"writer": args.writer or "external", "method_rule": args.method, "scope_rule": args.scope} if args.external else {}), "entries_total": sum(len(v) for v in lib.values()),
                 "truth": scenarios[sid]["answer"].get("explanation")}
        log.append(entry)
        log_path.write_text(json.dumps(log, ensure_ascii=False, indent=1) + "\n", encoding="utf-8")
        print(json.dumps({k: entry[k] for k in ("scenario", "lesson", "entries_total")}, ensure_ascii=False), flush=True)
        for a in applied:
            print("   ", "ok " if a["applied"] else "SKIP", json.dumps(a["change"], ensure_ascii=False)[:260], a.get("why", ""), flush=True)


if __name__ == "__main__":
    main()
