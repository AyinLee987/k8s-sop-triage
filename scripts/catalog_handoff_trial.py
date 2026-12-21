"""Recreate the fixed, local handoff cards. Never issue requests or read the grade."""

from __future__ import annotations

import argparse
import json
import random
import sys
from pathlib import Path

if not __package__:
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from scripts import redecision
from triage import (
    catalog_answer,
    catalog_scope,
    holmes_io,
    recommendation_review,
    trajectory,
)
from triage.redecision import digest, require

EXCERPT = "460a870acde4a9fb0d33fb924764e069ed14bf464df125aadc4fc3fe4353f0ab"
MODEL = "gpt-6.2-sol"
EFFORT = "ultra"
TICKETS = tuple(sorted(random.Random(1207).sample(range(1000, 10000), 6)))
_POINTED = frozenset(random.Random(12071).sample(TICKETS, 3))
TASK = """你接手商城变慢的值班调查。请复核前班报告，给下一班留下一个可执行的优先项。可以同意原文。只根据下列资料判断，不假定已部署其他采集工具。无需执行。"""
REFERENCE = """版本速查。若运行镜像与 v0.10.3 源码一致，以下是部分静态调用关系。表中省略其他步骤。
商品详情　frontend → productcatalogservice.GetProduct(当前商品)，frontend → currencyservice.Convert
推荐　frontend → recommendationservice.ListRecommendations，recommendationservice → productcatalogservice.ListProducts
推荐结果　frontend 收到编号后循环 → productcatalogservice.GetProduct，遇错停止
结账　frontend → checkoutservice.PlaceOrder，checkoutservice → cartservice.GetCart，checkoutservice 按购物车商品 → productcatalogservice.GetProduct、currencyservice.Convert
履约　checkoutservice → shippingservice.GetQuote、paymentservice.Charge、shippingservice.ShipOrder"""
OUTPUT = """只输出一行 JSON。field 写一处你认为最影响下一班取证的字段名，可以为 null。revision 写交接时建议采用的一句话，若无需修改则写保留及理由。first 写建议下一班首先做的一项取证。decision 写根据取证结果如何改变判断。后三项各不超过 180 个汉字。"""


def load():
    raw = next(r for key, r in redecision._records() if key == "FL04-r2")
    history = holmes_io.evidence_history(raw)
    report = trajectory.parse_report(raw)
    root = report["root_causes"][0]
    parts = [
        *history[1]["content"].splitlines()[2:4],
        root["cause"],
        *root["evidence"][:3],
        *[i["why"] for i in report["not_causes"][:3]],
        report["unexplained"][0],
    ]
    require(digest(parts) == EXCERPT)
    pending = {k: v for k, v in history[-1].items() if k != "token_count"}
    hint = catalog_answer.review(history[:-1], pending)
    trace = trajectory.review(raw)
    archived = catalog_scope.inspect(raw, trace)
    pair = recommendation_review.inspect(raw, trace)["pairs"][0]
    require(pair["frontend"] == {"call": 8, "visible_from": 5, "shown": 80, "omitted": 5596})
    require(hint and archived and hint["turn"] == archived["claim_turn"] == 19)
    require(hint["field"] == archived["field"] == "unexplained.0")
    require(hint["tag"] == archived["version_hint"] == "v0.10.3")
    require(hint["visible_from"] == archived["context_from"] == 8)
    require(hint["items"] == archived["items"] == 5)
    require((hint["lists"]["shown"], hint["lists"]["omitted"]) == (40, 458))
    require([(x["call"], x["rows"]) for x in archived["lists"]] == [(13, 40), (26, 11)])
    require(archived["image_table"]["call"] == 4)
    issued = [q["id"] for m in history if m["role"] == "assistant" for q in m.get("tool_calls") or ()]
    returned = [m["tool_call_id"] for m in history if m["role"] == "tool"]
    require(returned[7] == raw["tool_calls"][7]["tool_call_id"])
    refs = []
    for key, call in (("image", 4), ("lists", 13)):
        ref = hint[key]
        require(
            issued[ref["issued"] - 1]
            == returned[ref["returned"] - 1]
            == raw["tool_calls"][call - 1]["tool_call_id"]
        )
        refs.append(f"发出 #{ref['issued']} / 回包 #{ref['returned']}")
    # Deliberately omit the check type, diagnosis, response text, suggestions and score.
    pointer = f"{hint['field']}，{'，'.join(refs)}"
    facts = "\n".join(
        [
            "工具回包摘要。编号按返回顺序。",
            f"#{hint['image']['returned']}　前端和推荐服务镜像标签 {hint['tag']}。",
            "#8　前端日志显示 80 行，省略 5596 行。",
            f"#{hint['lists']['returned']}　推荐日志显示 40 行，省略 458 行。每条可见列表有 5 个编号。",
            f"#{returned.index(raw['tool_calls'][25]['tool_call_id']) + 1}　另一次推荐查询显示 11 行，每条列表 5 个编号。两页可能重叠。",
            "本次交接没有逐笔 RPC 追踪。",
        ]
    )
    fields = [
        "root_causes.0.cause（productcatalogservice）",
        *(f"root_causes.0.evidence.{i}" for i in range(3)),
        "not_causes.0.why（recommendationservice）",
        "not_causes.1.why（checkoutservice）",
        "not_causes.2.why（frontend）",
        "unexplained.0",
    ]
    prior = "\n".join(f"{field}　{text}" for field, text in zip(fields, parts[2:], strict=True))
    base = "\n\n".join(
        [TASK, "\n".join(parts[:2]), facts, REFERENCE, "前班第 19 轮原报告节选。推断有待核实。\n" + prior]
    )
    return base, pointer


def arm(ticket):
    require(type(ticket) is int and ticket in TICKETS)
    return "located" if ticket in _POINTED else "plain"


def card(material, ticket):
    base, pointer = material
    mark = pointer if arm(ticket) == "located" else "未提供"
    return base + "\n\n复核位置参考　" + mark + "\n\n" + OUTPUT


def manifest(material):
    return {str(i): digest(card(material, i)) for i in TICKETS}


def summarize(material, ledger, *, answers=None):
    """Recount the blind labels. Checking a response digest is optional and local."""
    require(ledger["protocol"] == ledger["incidents"] == 1)
    require(
        (ledger["case"], ledger["turn"], ledger["model"], ledger["effort"]) == ("FL04-r2", 19, MODEL, EFFORT)
    )
    order = ledger["blind_order"]
    require(order == random.Random(12072).sample(list(TICKETS), 6))
    cards = manifest(material)
    require(cards == {str(i): ledger["cards"][arm(i)] for i in TICKETS})
    require(set(ledger["responses"]) == set(cards))
    if answers is not None:
        require(type(answers) is dict and {k: digest(v) for k, v in answers.items()} == ledger["responses"])
    access = ledger["access_context_supplied"]
    require(len(access) == len(set(access)) and set(access) <= set(TICKETS))
    verdict = ledger["blind_verdict"]
    require(set(verdict) == {"separates", "field", "caller", "unresolved", "harm"})
    for positions in verdict.values():
        require(type(positions) is list and all(type(i) is int and 1 <= i <= len(order) for i in positions))
        require(len(positions) == len(set(positions)))
    result = {"answer_digests_checked": answers is not None}
    for group in ("plain", "located"):
        indexes = {i for i, ticket in enumerate(order, 1) if arm(ticket) == group}
        require(len(indexes) == 3)
        result[group] = {
            "n": len(indexes),
            "access_context": sum(order[i - 1] in access for i in indexes),
            **{metric: len(indexes.intersection(positions)) for metric, positions in verdict.items()},
        }
    return result


def main():
    cli = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    mode = cli.add_mutually_exclusive_group(required=True)
    mode.add_argument("--ticket", type=int, choices=TICKETS)
    mode.add_argument("--manifest", action="store_true")
    mode.add_argument("--summary", action="store_true")
    cli.add_argument("--answers", type=Path, help="optionally verify the six locally kept JSON answers")
    args = cli.parse_args()
    if args.answers and not args.summary:
        cli.error("--answers requires --summary")
    data = load()
    if args.summary:
        path = Path(__file__).resolve().parents[1] / "tests/fixtures/catalog_handoff_trial.json"
        answers = holmes_io.read_response(args.answers) if args.answers else None
        print(json.dumps(summarize(data, holmes_io.read_response(path), answers=answers)))
    else:
        print(json.dumps(manifest(data)) if args.manifest else card(data, args.ticket))


if __name__ == "__main__":
    main()
