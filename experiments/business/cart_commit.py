"""Compare local cart commit policies on identical, observed checkout interleavings."""

from __future__ import annotations

import argparse
import http.client
import json
import secrets
import shutil
import uuid
from collections import Counter
from pathlib import Path
from tempfile import TemporaryDirectory

from triage.business_probe import _target
from triage.holmes_io import parse_object

from . import cart_evidence, cart_ordering, cart_race, runtime, upstream

MODES = ("baseline", "add", "subtract", "both")
CHECKS = [
    "baseline_wire",
    "first_add",
    "overlapping_adds",
    "preserve_other_skus",
    "duplicate_sku",
    "invalid_quantity",
    "overflow",
    "browse_keeps_snapshot",
    "unknown_order",
    "wrong_user",
    "duplicate_commit",
    "concurrent_orders",
    "insufficient_quantity",
    "manual_clear",
    "clear_then_readd",
]


def install(root):
    """Apply order-marker wiring to a disposable loopback build. No global client headers."""
    checkout, cart = root / upstream.CHECKOUT, root / upstream.CART
    fixture = checkout / "fixture"
    overlay = upstream.HERE / "overlay"
    if (fixture / "main.go").read_bytes() != (overlay / "fixture.go").read_bytes():
        raise ValueError("expected a new local fixture")
    cart_race.install(root)
    upstream._replace(
        checkout / "main.go",
        "prep, err := cs.prepareOrderItemsAndShippingQuoteFromCart(",
        "ctx = context.WithValue(ctx, cartOrderKey{}, orderID.String())\n\t"
        "prep, err := cs.prepareOrderItemsAndShippingQuoteFromCart(",
    )
    for op in ("GetCart", "EmptyCart"):
        upstream._replace(checkout / "main.go", f".{op}(ctx, &pb.", f".{op}(orderCart(ctx), &pb.")
        upstream._replace(fixture / "main.go", f"f.cart.{op}(ctx, req)", f"f.cart.{op}(forwardOrder(ctx), req)")
    for path, name in ((checkout, "cart_order.go"), (fixture, "cart_forward.go")):
        shutil.copyfile(overlay / name, path / name)
    for name in ("CartCommit.cs", "CartTrial.cs"):
        shutil.copyfile(overlay / name, cart / "cartstore" / name)
    upstream._replace(
        cart / "Startup.cs",
        "provider.GetRequiredService<Microsoft.Extensions.Caching.Distributed.IDistributedCache>()));",
        "provider.GetRequiredService<Microsoft.Extensions.Caching.Distributed.IDistributedCache>(), new CartTrial()));",
    )
    for op in ("Get", "Empty"):
        upstream._replace(
            cart / "services" / "CartService.cs",
            f"_cartStore.{op}CartAsync(request.UserId)",
            f"((RaceStore)_cartStore).{op}ForOrder(request.UserId, CartTrial.Order(context))",
        )


def checks(source):
    with TemporaryDirectory(prefix="cart-policy-check-") as folder:
        root = Path(folder).resolve() / "lab"
        upstream.copy_sources(root, source)
        harness = upstream.HERE / "overlay"
        shutil.copyfile(harness / "CartCommit.cs", root / upstream.CART / "CartCommit.cs")
        shutil.copyfile(harness / "CartCommitChecks.cs", root / upstream.CART / "Program.cs")
        result = parse_object(cart_ordering.run_checks(root))
        if result != {"checks": CHECKS}:
            raise ValueError("missing cart commit checks")
        return result["checks"]


def _manual_clear(url):
    host, port = _target(url, True)
    if host != "127.0.0.1":
        raise ValueError("loopback only")
    user = "b05e0001" + str(uuid.uuid4())[8:]
    if cart_race._cart(port, user):
        raise RuntimeError("new cart not empty")
    cart_race._post(port, user, quantity=2)
    if cart_race._cart(port, user) != 2:
        raise RuntimeError("control add failed")
    conn = http.client.HTTPConnection(host, port, timeout=5)
    try:
        conn.request("POST", "/cart/empty", headers={"Cookie": f"shop_session-id={user}; shop_currency=USD"})
        reply = conn.getresponse()
        if reply.status != 302 or reply.getheader("Location") != "/":
            raise RuntimeError("unexpected manual clear response")
    finally:
        conn.close()
    if cart_race._cart(port, user):
        raise RuntimeError("manual clear left residual items")


def verify(source):
    source = Path(source).resolve(strict=True)
    safety = checks(source)
    trials, used = {}, set()
    with TemporaryDirectory(prefix="cart-commit-") as folder:
        root = Path(folder).resolve() / "lab"
        upstream.copy_sources(root, source)
        runtime.offline_build(root, cart_trial=True)
        control, events = root / "probe.control", root / "events.jsonl"
        marker, log = Path(str(control) + ".mode"), Path(str(control) + ".paired")
        with runtime.services(root, control, events, amounts=True) as url:
            modes = list(MODES)
            secrets.SystemRandom().shuffle(modes)
            for mode in modes:
                marker.write_text(mode, encoding="ascii")
                offset = log.stat().st_size if log.exists() else 0
                result = cart_race.exercise(url, control, events, mode=mode, used=used)
                _manual_clear(url)
                with log.open("rb") as f:
                    f.seek(offset)
                    if f.read().decode("ascii").splitlines() != [mode] * result["orders"]:
                        raise ValueError("missing or unmatched checkout scope")
                trials[mode] = result
    return {"checks": safety, "manual_clear": len(MODES), "trials": {m: trials[m] for m in MODES}}


def _same(a, b):
    # Prevent bool == int or integer-valued floats from passing an evidence check.
    return json.dumps(a, sort_keys=True, allow_nan=False) == json.dumps(b, sort_keys=True, allow_nan=False)


def _index(result):
    if (
        set(result) != {"revision", "orders", "samples"}
        or result["revision"] != upstream.REVISION
        or not _same(result["orders"], len(cart_race.GATES) * len(cart_race.PAIRS))
        or not isinstance(result["samples"], list)
    ):
        raise ValueError("unsupported experiment")
    rows = {(s["case"], *s["http"]["added"]): s for s in result["samples"]}
    if len(rows) != len(result["samples"]) or len(rows) != result["orders"]:
        raise ValueError("duplicate or missing conditions")
    return rows


def _diff(row):
    return row["paid_units"] + row["pages"][-1] - sum(row["http"]["added"])


def compare(data):
    """Pair by schedule *and* requested quantities. Only report verified full runs."""
    if (
        set(data) != {"trials", "checks", "manual_clear"}
        or data["checks"] != CHECKS
        or not _same(data["manual_clear"], len(MODES))
        or set(data["trials"]) != set(MODES)
    ):
        raise ValueError("missing trial or control")
    arms = data["trials"]
    cart_evidence.audit(arms["baseline"])
    original = _index(arms["baseline"])
    counts, examples, corrections = {}, {}, {}
    for mode in MODES:
        rows = _index(arms[mode])
        if rows.keys() != original.keys():
            raise ValueError("unmatched interleavings")
        summary = Counter()
        effects = {}
        for key, row in rows.items():
            case, initial, delta = key
            prior = original[key]
            ops, paid, middle, final = cart_race._model(case, initial, delta, mode)
            expected_cache = [
                {"op": op, "action": a, "version": v, "quantity": q, "lines": int(q > 0), "delta": d}
                for op, a, v, q, d in ops
            ]
            expected = {
                **prior,
                "pages": [initial, middle, final],
                "cache": expected_cache,
                "rpc": cart_race.returns(middle, final),
            }
            if paid != prior["paid_units"] or not _same(row, expected):
                raise ValueError("different request, settlement, observation or control")
            old, diff = _diff(prior), _diff(row)
            summary["excess" if diff > 0 else "missing" if diff < 0 else "balanced"] += 1
            if old and not diff:
                summary["corrected"] += 1
            if not old and diff:
                summary["regressed"] += 1
            effects[key] = diff
            if initial == 2 and case in ("ABCDE", "CABDE", "ACDEB", "larger"):
                examples.setdefault(case, {})[mode] = row["pages"][-1]
        counts[mode] = summary
        corrections[mode] = effects

    # An independent intervention comparison. Which single change removed each violation?
    attribution = Counter()
    for key, old in corrections["baseline"].items():
        if not old:
            continue
        candidates = tuple(m for m in ("add", "subtract") if corrections[m][key] == 0)
        location = cart_evidence._checked(original[key]).mechanism
        attribution[location, candidates] += 1
    return counts, examples, attribution


def markdown(data):
    counts, examples, attribution = compare(data)
    names = {"baseline": "原逻辑", "add": "仅改加购", "subtract": "仅改结账扣减", "both": "两项一起改"}
    n = data["trials"]["baseline"]["orders"]
    lines = [
        "# 加购与清空并发时的配对干预",
        "",
        (
            f"四组共 {len(MODES) * n} 笔本地模拟订单，按相同数量和访问顺序配成 {n} 组。"
            "每组核对了前端请求、模拟扣款、确认商品件数、页面读数与缓存版本。"
        ),
        "",
        "| 干预 | 数量相符 | 多出 | 缺少 | 消除原差额 | 新增差额 |",
        "| --- | ---: | ---: | ---: | ---: | ---: |",
    ]
    for mode in MODES:
        c = counts[mode]
        lines.append(
            f"| {names[mode]} | {c['balanced']} | {c['excess']} | {c['missing']} | {c['corrected']} | {c['regressed']} |"
        )
    lines += [
        "",
        "## 复核器的归因能否预测哪项干预有效",
        "",
        "只给复核器原逻辑的订单、页面和缓存记录，隐藏调度码和其他三组结果。再比较哪些单项干预实际消除了差额。",
        "",
        "| 版本记录支持的机制 | 单独生效的干预 | 订单数 |",
        "| --- | --- | ---: |",
    ]
    for (issue, effective), number in sorted(attribution.items()):
        intervention = "、".join(names[m] for m in effective) or "无"
        lines.append(f"| {cart_evidence.NAMES[issue]} | {intervention} | {number} |")
    lines += [
        "",
        "## 原有 2 件时，最后在购物车看到多少件",
        "",
        "| 访问顺序 | 再加 | 订单 | 原逻辑 | 仅改加购 | 仅改扣减 | 同时改 |",
        "| --- | ---: | ---: | ---: | ---: | ---: | ---: |",
    ]
    for case in ("ABCDE", "CABDE", "ACDEB", "larger"):
        prior = next(
            row for row in data["trials"]["baseline"]["samples"] if row["case"] == case and row["pages"][0] == 2
        )
        results = " | ".join(str(examples[case][mode]) for mode in MODES)
        lines.append(
            f"| {case if case != 'larger' else 'CDEAB 加量对照'} | {prior['http']['added'][1]} | {prior['paid_units']} | {results} |"
        )
    lines += [
        "",
        (
            "A 加购读，B 加购提交，C 下单读，D 购物车清理，E 结账后中途读取。加购响应均延至 E 之后。"
            "加购干预在 B 用当前数量增加本次增量，清理干预在 D 只扣除与订单关联的快照数量。"
        ),
        "",
        (
            f"另有 {len(CHECKS)} 项本机断言和 {data['manual_clear']} 次独立手动清空检查。"
            "这里使用单进程内存缓存和模拟支付，按指定顺序编排，不反映线上故障率、分布式一致性或模型准确率。"
        ),
    ]
    return "\n".join(lines) + "\n"


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--source", type=Path, required=True)
    parser.add_argument("--out", type=Path, required=True)
    args = parser.parse_args(argv)
    args.out.mkdir(parents=True, exist_ok=False)
    data = verify(args.source)
    summary = markdown(data)
    with (args.out / "orders.json").open("x", encoding="utf8", newline="\n") as f:
        json.dump(data, f, separators=(",", ":"), allow_nan=False)
    with (args.out / "comparison.md").open("x", encoding="utf8", newline="\n") as f:
        f.write(summary)


if __name__ == "__main__":
    main()
