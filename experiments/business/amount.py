"""Paired amount experiments with real checkout logic and a loopback payment double."""

from __future__ import annotations

import argparse
import json
from pathlib import Path
import secrets
import shutil
from tempfile import TemporaryDirectory
import time

from triage.business_probe import run_once
from .amount_monitor import publish as publish_observations
from .lab import _write
from .runtime import build, services
from .upstream import CHECKOUT, FRONTEND, HERE, REVISION, _replace, copy_sources

# Prices are the independent contract for the fixture, in integer US cents.
# Equal fees, unlike prices, and a whole-dollar SKU are deliberate controls.
PRICES = {"OLJCESPC7Z": (517, 200), "66VCHS5JN2": (200, 200), "1YMWWN1N4O": (729, 350)}
CASES = {
    "M00": (None, "healthy"),
    "M01": ("checkoutservice", "unit_once"),
    "M02": ("checkoutservice", "shipping_twice"),
    "M03": ("frontend", "unit_once"),
    "M04": ("checkoutservice", "shipping_per_unit"),
    "M05": ("checkoutservice", "unit_drop_fraction"),
    "M06": ("frontend", "shipping_per_unit"),
}
SCHEMA = "boutique-amount-v1"
PROMPT = (
    "在模拟商城中，每笔订单只有一种商品，无税和折扣，每单只收一次运费。所有金额均为美元分。"
    "逐笔核对购物车展示 cart、订单回执 receipt、支付服务收到的 Charge 请求 charge。"
    "unit 与 shipping 分别为服务实际报价，order_unit 与 order_shipping 来自 checkoutservice 发给模拟邮件服务的订单明细。"
    "此实验中明细与发送给 frontend 的订单一致，数量已核对。两个展示页由 frontend 渲染，checkoutservice 负责结算。"
    "根据 orders 判断异常所在服务及机制，计算每笔三个渠道的有符号差额（观测减应付），"
    "再预测 forecast 中新订单的差额。健康时 object 为 null。"
)


def prepare(root: Path, source: Path | None):
    copy_sources(root, source)
    for service in (CHECKOUT, FRONTEND):
        shutil.copyfile(HERE / "overlay/guard.go", root / service / "guard.go")
    shutil.copyfile(HERE / "overlay/amount_checkout.go", root / CHECKOUT / "amount.go")
    _replace(
        root / CHECKOUT / "main.go",
        "multPrice := money.MultiplySlow(*it.Cost, uint32(it.GetItem().GetQuantity()))",
        "multPrice := chargeLine(req.UserId, it, prep.shippingCostLocalized)",
    )
    _replace(
        root / FRONTEND / "handlers.go",
        "multPrice := money.MultiplySlow(*v.GetCost(), uint32(v.GetItem().GetQuantity()))",
        """quantity := uint32(v.GetItem().GetQuantity())
        if quantity > 1 && probeCase(sessionID(r)) == "M03" { quantity = 1 }
        multPrice := money.MultiplySlow(*v.GetCost(), quantity)""",
    )
    _replace(
        root / FRONTEND / "handlers.go",
        "totalPrice = money.Must(money.Sum(totalPrice, *shippingCost))",
        """fee := *shippingCost
    if len(cart) == 1 && cart[0].Quantity > 1 && probeCase(sessionID(r)) == "M06" {
        fee = money.MultiplySlow(fee, uint32(cart[0].Quantity))
    }
    totalPrice = money.Must(money.Sum(totalPrice, fee))""",
    )


def cents(record):
    units, nanos = record["units"], record["nanos"]
    if (
        record["currency"] != "USD"
        or type(units) is not int
        or type(nanos) is not int
        or units < 0
        or not 0 <= nanos < 1_000_000_000
        or nanos % 10_000_000
    ):
        raise ValueError("expected an exact, non-negative USD-cent value")
    return units * 100 + nanos // 10_000_000


def deltas(row):
    expected = row["unit"] * row["quantity"] + row["shipping"]
    return [row[k] - expected for k in ("cart", "receipt", "charge")]


def signature(case, sku, q):
    """Analytical oracle independent of the fault implementations and HTTP responses."""
    unit, fee = PRICES[sku]
    missed = -(q - 1) * unit
    excess = (q - 1) * fee
    lost = -q * (unit % 100) if q > 1 else 0
    return {
        "M00": [0, 0, 0],
        "M01": [0, 0, missed],
        "M02": [0, 0, fee if q > 1 else 0],
        "M03": [0, missed, 0],
        "M04": [0, 0, excess],
        "M05": [0, lost, lost],
        "M06": [excess, 0, 0],
    }[case]


def verify_order(case, sku, q, result, records):
    """Use actual page totals and the recorded gRPC request. Never synthesize missing prices."""
    amounts = {"catalog": [], "shipping": [], "charge": [], "order_unit": [], "order_shipping": []}
    calls, quantities = [], []
    for event in records:
        if event.get("kind") == "order_quantity":
            quantities.append(event["quantity"])
        elif "kind" in event:
            amounts[event["kind"]].append(cents(event))
        else:
            calls.append(event)
    if (
        len(amounts["catalog"]) != 3
        or len(amounts["shipping"]) != 2
        or len(amounts["charge"]) != 1
        or len(set(amounts["catalog"])) != 1
        or len(set(amounts["shipping"])) != 1
        or (amounts["catalog"][0], amounts["shipping"][0]) != PRICES[sku]
    ):
        raise RuntimeError("missing, repeated or inconsistent quote / charge")
    unit, fee = PRICES[sku]
    billed_unit = unit // 100 * 100 if case == "M05" and q > 1 else unit
    if quantities != [q] or amounts["order_unit"] != [billed_unit] or amounts["order_shipping"] != [fee]:
        raise RuntimeError("order lines inconsistent with expected checkout")
    if (
        [e["method"] for e in calls]
        != [
            "cartservice.GetCart",
            "cartservice.AddItem",
            "cartservice.GetCart",
            "cartservice.GetCart",
            "paymentservice.Charge",
            "cartservice.EmptyCart",
            "emailservice.SendOrderConfirmation",
            "cartservice.GetCart",
        ]
        or any(e["status"] != "OK" for e in calls)
        or len({e["session"] for e in calls if e["method"].startswith("cartservice.")}) != 1
        or [e["lines"] for e in calls if e["method"] == "cartservice.GetCart"] != [0, 1, 1, 0]
    ):
        raise RuntimeError("invalid checkout transaction")
    if (
        result.stage != "done"
        or result.http_status != 200
        or result.checks["cart_contents"] != "pass"
        or result.checks["cart_cleared"] != "pass"
        or type(result.cart_cents) is not int
        or type(result.receipt_cents) is not int
    ):
        raise RuntimeError(f"unverified page: {result.stage}/{result.reason}")
    same = result.cart_cents == result.receipt_cents
    if result.status != ("ok" if same else "violation") or result.checks["display_total"] != (
        "pass" if same else "fail"
    ):
        raise RuntimeError("inconsistent page verdict")
    row = {
        "sku": sku,
        "quantity": q,
        "unit": amounts["catalog"][0],
        "shipping": amounts["shipping"][0],
        "order_unit": amounts["order_unit"][0],
        "order_shipping": amounts["order_shipping"][0],
        "cart": result.cart_cents,
        "receipt": result.receipt_cents,
        "charge": amounts["charge"][0],
    }
    if deltas(row) != signature(case, sku, q):
        raise RuntimeError(f"{case}: intervention not observed for {sku} x{q}")
    return row


VISIBLE = [(sku, q) for sku in PRICES for q in (1, 2, 3)]
FORECAST = [("OLJCESPC7Z", 4), ("1YMWWN1N4O", 4)]


def exercise(url, control, events):
    def observe(case, sku, quantity):
        offset = events.stat().st_size
        result = run_once(url, sandbox=True, product_id=sku, quantity=quantity)
        with events.open("rb") as log:
            log.seek(offset)
            return verify_order(case, sku, quantity, result, [json.loads(line) for line in log])

    def batch(case):
        pairs = VISIBLE + FORECAST
        secrets.SystemRandom().shuffle(pairs)
        return [observe(case, sku, q) for sku, q in pairs]

    if control.exists():
        raise FileExistsError(control)
    batch("M00")
    rows = {}
    cases = list(CASES)
    secrets.SystemRandom().shuffle(cases)
    for key in cases:
        try:
            if key != "M00":
                with control.open("x", encoding="ascii") as stream:
                    stream.write(f"{key} {int(time.time())}")
            rows[key] = batch(key)
        finally:
            control.unlink(missing_ok=True)
        batch("M00")

    for case in ("M02", "M03"):
        try:
            with control.open("x", encoding="ascii") as stream:
                stream.write(f"{case} {int(time.time()) - 61}")
            observe("M00", "OLJCESPC7Z", 3)
        finally:
            control.unlink(missing_ok=True)
    return rows


def split(rows):
    visible, forecast = [], []
    truth = {"effects": [], "forecast": []}
    for index, row in enumerate(rows, 1):
        changes = deltas(row)
        if (row["sku"], row["quantity"]) in FORECAST:
            forecast.append({"order": index, **{k: row[k] for k in ("sku", "quantity", "unit", "shipping")}})
            truth["forecast"].append([index, *changes])
        else:
            visible.append({"order": index, **row})
            if any(changes):
                truth["effects"].append([index, *changes])
    return {
        "schema": SCHEMA,
        "prompt": PROMPT,
        "orders": visible,
        "forecast": forecast,
        "format": {
            "object": [None, "frontend", "checkoutservice"],
            "mechanism": sorted({m for _, m in CASES.values()}),
            "effects": "只列差额非零的公开订单。每行 [order, cart差额, receipt差额, charge差额]",
            "forecast": "全部预测订单，同格式，包含三项均为 0 的订单。",
        },
    }, truth


def visibility(rows):
    """Compare the page-only check with the observed charge on public orders only."""
    counts = {
        "orders": 0,
        "charge_mismatch": 0,
        "charge_mismatch_with_agreeing_pages": 0,
        "page_disagreement_with_correct_charge": 0,
    }
    for observations in rows.values():
        for row in observations:
            if (row["sku"], row["quantity"]) in FORECAST:
                continue
            wrong = deltas(row)[2] != 0
            agree = row["cart"] == row["receipt"]
            counts["orders"] += 1
            counts["charge_mismatch"] += int(wrong)
            counts["charge_mismatch_with_agreeing_pages"] += int(wrong and agree)
            counts["page_disagreement_with_correct_charge"] += int(not wrong and not agree)
    return counts


def export(rows, out):
    if set(rows) != set(CASES):
        raise ValueError("incomplete amount run")
    out.mkdir(parents=True, exist_ok=False)
    private = out / "private"
    private.mkdir(mode=0o700)
    answers = {}
    for case, observations in rows.items():
        task, truth = split(observations)
        key = secrets.token_hex(12)
        folder = out / "tasks" / key
        folder.mkdir(parents=True)
        _write(folder / "task.json", task)
        obj, mechanism = CASES[case]
        answers[key] = {"case": case, "object": obj, "mechanism": mechanism, **truth}
    publish_observations(out / "tasks", private)
    _write(private / "visibility.json", visibility(rows))
    _write(private / "answers.json", {"schema": SCHEMA, "upstream": REVISION, "answers": answers})


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    source = parser.add_mutually_exclusive_group(required=True)
    source.add_argument("--source", type=Path)
    source.add_argument("--fetch", action="store_true")
    parser.add_argument("--out", type=Path, required=True)
    args = parser.parse_args()
    if args.out.exists():
        parser.error("destination must not exist")
    with TemporaryDirectory(prefix="boutique-amount-") as d:
        root = Path(d).resolve() / "lab"
        prepare(root, args.source)
        build(root)
        control = root / "probe.control"
        events = root / "events.jsonl"
        with services(root, control, events, amounts=True) as url:
            rows = exercise(url, control, events)
    export(rows, args.out)
    print(json.dumps(visibility(rows)))
    print(f"Verified {len(rows)} amount tasks, full recovery matrices, and both TTL guards.")


if __name__ == "__main__":
    main()
