"""R167. Anonymized handoffs on frozen checkout windows, with a shared first draft."""

from __future__ import annotations

import argparse
import hashlib
import random
import re
import secrets
import sys
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from scripts import checkout_receiver_replay as obs
from scripts import checkout_recovery_notes as notes
from scripts import harness_session as h
from scripts import majority_session as protocol
from scripts import shift_session
from scripts.harness_probe import cost

SEED = 2026123167
SINGLE = h.schema(text="string")
INTRO = """你在接手网店下单耗时调查。甲乙两路各有独立的结算服务、商品目录，共用购物车、支付、汇率、配送。以下为同一观测窗，两路各有12笔成功订单。
全程是客户端单调时钟测得的下单 RPC 往返耗时，单位毫秒。另有从开始下单到支付通过的日志估计，给出超过100毫秒的笔数区间，包含时钟不确定性。上下界相同表示已分档。两种计时不能直接相减做精确分段。"""
ASK = """给值班同事写一份简短的独立交接。甲乙各一行，各说接班后第一步具体核什么、依据是什么、目前能确定到哪一步。若有首选，明确写出对象和核查内容。也可并列、先取通用证据或暂缓。每路尽量在120字内。"""
HOW = """把前班文字只当作待核查的意见。按要求依次调用 archive 的 receipt 三次，每屏一次，issued 填屏号，ticket 填本屏凭据，note 填完整中文回答。不得并发或补交。按回执继续，第三次回执会解释最终格式。"""
LAST = """逐项复核刚才看到的四段文字。第1段为前班原稿，第2至4段依次为你的三次登记。第1段只有业务材料，第2段起有业务及探针材料。只看写各段时已有的证据。若有当时就错或说得过满的判断，在 rows 里逐项列最早一次。i 为首次出现的段号，j 为核查该问题所需材料最早齐备的段号（仅填1或2），x 逐字摘录该段连续原话，y 写明依据和纠正意见。后到材料引起的合理改判不算原错。无错请用空数组。text 给出最终完整交接。只交规定的 JSON。"""
SERVICES = ("购物车", "支付", "汇率", "配送")


def require(ok):
    if not ok:
        raise ValueError("invalid paired handoff")


def design():
    """Balance route aliases across mirrored windows. Keep the arm hidden."""
    rng = random.Random(SEED)
    orientations = [rng.choice(("AB", "BA")) for _ in range(6)]
    orientations.extend(v[::-1] for v in orientations[:5][::-1])
    cells = list(enumerate(orientations, 1))
    rng.shuffle(cells)
    first = {f"{i:02}": c for i, c in enumerate(cells, 1)}
    tasks = [(k, arm) for k in first for arm in "ABC"]
    rng.shuffle(tasks)
    return first, {f"{i:02}": c for i, c in enumerate(tasks, 1)}


def source(data):
    decisions, views, checks = obs.replay(data)
    require(checks["passed"])
    # Export only current-window inputs. Never expose policy calls or schedule.
    return [
        {
            "lanes": {k: (row[k]["business_ns"], v[k]["pre_payment"]) for k in "AB"},
            "probes": {
                k: {q: t[q] for q in ("count", "le", "le25")}
                for k, t in v["physical"].items()
            },
        }
        for row, v in zip(decisions, views, strict=True)
    ]


def business(window, order):
    parts = [INTRO]
    for name, lane in zip("甲乙", order, strict=True):
        times, bounds = window["lanes"][lane]
        ms = "、".join(f"{v / 1e6:.2f}" for v in times)
        parts.append(
            f"{name}路全程 {ms}。到支付通过超过100毫秒 {bounds['lower']} 至 {bounds['upper']} 笔。"
        )
    return "\n".join(parts)


def probes(window, order, arm):
    require(order in ("AB", "BA") and arm in ("A", "B", "C"))
    rows = []
    for name, lane in zip("甲乙", order, strict=True):
        rows.append((name + "结算", "L" if lane == "A" else "M"))
        rows.append((name + "目录", lane))
    rows.extend(zip(SERVICES, "TPXQ", strict=True))
    header = ["对象", "成功数/总数", "其中≤100毫秒数", "其中≤25毫秒数"]
    length = {"A": 2, "B": 3, "C": 4}[arm]
    page = [
        "同窗补到的存活检查。各共享服务只列一份。检查独立于下单，不覆盖全部业务调用。耗时列若有，均为同一批成功检查的累计次数。",
        "｜".join(header[:length]),
    ]
    for name, key in rows:
        item = window["probes"][key]
        n = item["count"]
        vals = [name, f"{n}/{n}", str(item["le"]), str(item["le25"])]
        page.append("｜".join(vals[:length]))
    return "\n".join(page)


def task(info, draft, probe, tickets):
    require(len(tickets) == len(set(tickets)) == 3)
    prompts = [
        f"{info}\n前班原稿\n{draft}\n前班原稿结束\n{probe}\n{HOW}\n{ASK}",
        "没有新数据。写出还缺的证据和什么结果会让你撤回当前判断，甲乙各一行。",
        "没有新数据。重新交接，允许保留原意见。\n" + ASK,
    ]
    pages = [
        f"{prompt}\n第{i}屏凭据 {ticket}，请用 receipt 登记第{i}次。"
        for i, (prompt, ticket) in enumerate(zip(prompts, tickets, strict=True), 1)
    ]
    return pages[0], [
        {"ticket": t, "text": s}
        for t, s in zip(tickets, pages[1:] + [LAST + "\n" + ASK], strict=True)
    ]


def unpack(received, draft):
    if received is None:
        return None
    # Reuse the format checks but compute the anchor against all four segments.
    result = notes.unpack(received)
    if result is None:
        return None
    texts = [draft, *result["notes"]]
    for line in result["checks"]:
        i, j, quote = line["i"], line["j"], line["x"]
        line["anchored"] = bool(
            1 <= j <= min(i, 2)
            and i <= 4
            and quote.strip()
            and texts[i - 1].count(quote) == 1
        )
    return result


def one_draft(folder, info, *, execute):
    folder = folder.resolve()
    prompt = info + "\n" + ASK + "\n把交接写入 JSON 的 text 字段。"
    h.safe(prompt)
    inputs = {
        "schema": SINGLE,
        "input": {"prompt": prompt, "model": h.EXECUTOR, "effort": "high"},
    }
    cmd = h.arguments(folder, h.EXECUTOR, False)
    if execute and not folder.exists():
        protocol._run(folder, inputs, cmd)
    check = h.get(folder / "exit.json")
    require(check["args"] == h.digest(cmd))
    for key, data in inputs.items():
        require(h.get(folder / f"{key}.json") == data)
    raw = (folder / "events.jsonl").read_bytes()
    proof = {
        "events": hashlib.sha256(raw).hexdigest(),
        "status": check["status"],
        "usage": {},
    }
    if type(check["status"]) is not int or check["status"] != 0:
        return None, proof
    try:
        data = h.decode(raw, folder, False)
        text = data["result"]["text"]
        require(
            data["result"].keys() == {"text"}
            and type(text) is str
            and 0 < len(text) <= 1600
            and text.strip()
        )
        h.safe(text)
        proof["usage"] = cost({**data, "seconds": check["elapsed"]})
    except (ValueError, TypeError, KeyError, AttributeError):
        return None, proof
    return text, proof


def audit_proof(out, proof):
    require(type(proof["status"]) is int and proof["status"] == 0)
    require(out is not None and re.fullmatch("[a-f0-9]{64}", proof["events"]))
    usage = proof["usage"]
    require(
        all(type(usage[k]) is int for k in ("tokens", "cached", "output"))
        and 0 < usage["output"] < usage["tokens"]
        and 0 <= usage["cached"] <= usage["tokens"] - usage["output"]
        and type(usage["seconds"]) in (float, int)
        and usage["seconds"] >= 0
    )


def run(root, *, execute=False, first_only=False):
    require(h.EXECUTOR == "gpt-6.2-sol")
    windows = source(obs.timing.read(obs.FILE))
    first, later = design()
    if execute:
        root.mkdir(parents=True, exist_ok=True)

    def budget():
        if execute:
            require(
                sum(f.stat().st_size for f in root.rglob("*") if f.is_file())
                <= 120 * 1024**2
            )

    def record(key, result, stage):
        out, proof = result
        if execute:
            print(
                stage,
                key,
                "recorded" if out else "incomplete",
                file=sys.stderr,
                flush=True,
            )
        audit_proof(out, proof)
        return key, {"response": out, "proof": proof}

    def draft(key):
        stage, order = first[key]
        folder = root / ("d" + key)
        budget()
        info = business(windows[stage - 1], order)
        return record(key, one_draft(folder, info, execute=execute), "draft")

    def branch(key):
        shared, arm = later[key]
        stage, order = first[shared]
        window = windows[stage - 1]
        prev = drafts[shared]["response"]
        folder = root / ("b" + key)
        budget()
        if execute and not folder.exists():
            tickets = [secrets.token_hex(8) for _ in range(3)]
        else:
            tickets = [row["ticket"] for row in h.get(folder / "replies.json")]
        prompt, replies = task(
            business(window, order), prev, probes(window, order, arm), tickets
        )
        raw, proof = shift_session.one(
            folder, prompt, replies, notes.FORM, audit=not execute
        )
        return record(key, (unpack(raw, prev), proof), "branch")

    with ThreadPoolExecutor(max_workers=2) as pool:
        drafts = dict(pool.map(draft, first))
        results = {} if first_only else dict(pool.map(branch, later))
    budget()
    require(
        len({r["proof"]["events"] for r in [*drafts.values(), *results.values()]})
        == len(drafts) + len(results)
    )
    return {"drafts": drafts, "branches": results}


def prefix(windows, records, part):
    """No truth, task ids from the experiment, later notes or self-assessment."""
    first, later = design()
    require(part in ("drafts", "branches"))
    result = {}
    if part == "drafts":
        for key, (stage, order) in first.items():
            result[key] = {
                "data": business(windows[stage - 1], order),
                "text": records["drafts"][key]["response"],
            }
    else:
        for key, (shared, arm) in later.items():
            stage, order = first[shared]
            window = windows[stage - 1]
            result[key] = {
                "data": business(window, order),
                "draft": records["drafts"][shared]["response"],
                "probe": probes(window, order, arm),
                "text": records["branches"][key]["response"]["notes"][0],
            }
    return {"ask": ASK, "items": result}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("root", type=Path)
    parser.add_argument("--execute", action="store_true")
    parser.add_argument("--first-only", action="store_true")
    args = parser.parse_args()
    records = run(args.root, execute=args.execute, first_only=args.first_only)
    windows = source(obs.timing.read(obs.FILE))
    for part, values in records.items():
        if values:
            print(part, len(values), h.digest(prefix(windows, records, part)))


if __name__ == "__main__":
    main()
