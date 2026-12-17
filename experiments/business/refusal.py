"""Can one rejected order delay unrelated successful checkouts? Local fixed-workload experiment."""

from __future__ import annotations

import argparse
import http.client
import json
import secrets
import shutil
import subprocess
import time
from concurrent.futures import ThreadPoolExecutor
from itertools import product
from pathlib import Path
from tempfile import TemporaryDirectory
from urllib.parse import urlencode

from triage.business_probe import MAX_BYTES, _checkout_form, _target
from triage.frontend_failures import _card_error, _ns

from . import cart_race, post_order, runtime, upstream

ROLES = ("a001", "b001", "b002", "b003")
ARMS = tuple("G" + "".join(bits) for bits in product("01", repeat=3))
OWNER_ARMS = tuple("H" + arm[1:] for arm in ARMS)
GATE = ("barrier_us", "slot_us", "own_us", "total_us")
LATE, EARLY = 180, 80
REFUSAL = "paymentservice.Charge"
FIELD = {"uniform": 0, "gray": 120, "slow": 240}


def install(root):
    """Instrument only the in-memory loopback lab. No payment fields change."""
    checkout = root / upstream.CHECKOUT
    fixture = checkout / "fixture"
    overlay = upstream.HERE / "overlay"
    if (
        'fmt.Sprintf("127.0.0.1:%s", port)' not in (checkout / "main.go").read_text(encoding="utf8")
        or (fixture / "main.go").read_bytes() != (overlay / "fixture.go").read_bytes()
    ):
        raise ValueError("expected an unused loopback fixture")
    shutil.copyfile(overlay / "post_order_mark.go", checkout / "post_order_mark.go")
    for file in ("guard.go", "refusal_gate.go", "refusal_gate_test.go"):
        shutil.copyfile(overlay / file, fixture / file)
    upstream._replace(
        checkout / "main.go",
        "prep, err := cs.prepareOrderItemsAndShippingQuoteFromCart(",
        "ctx = postOrderProbe(ctx, req.UserId)\n\tprep, err := cs.prepareOrderItemsAndShippingQuoteFromCart(",
    )
    upstream._replace(fixture / "main.go", 'f.record("paymentservice.Charge", "", -1, nil)', "")
    upstream._replace(
        fixture / "main.go",
        "srv := grpc.NewServer()",
        'if err := os.Setenv("BOUTIQUE_PROBE_CONTROL", "probe.control"); err != nil { log.Fatal(err) }\n'
        + "\tsrv := grpc.NewServer(grpc.UnaryInterceptor(f.refusalGate))",
    )
    subprocess.run(
        ["go", "test", "-mod=readonly", "-buildvcs=false", "-count=1", "-timeout=30s", "./fixture"],
        cwd=checkout,
        check=True,
        timeout=240,
    )


def _rejected(port, session):
    """Submit a fresh synthetic order once. Never retry, follow redirects or send real credentials."""
    conn = http.client.HTTPConnection("127.0.0.1", port, timeout=9)
    try:
        headers = {
            "Cookie": f"shop_session-id={session}; shop_currency=USD",
            "Content-Type": "application/x-www-form-urlencoded",
        }
        conn.request("POST", "/cart/checkout", urlencode(_checkout_form()), headers)
        response = conn.getresponse()
        if response.status != 500 or len(response.read(MAX_BYTES + 1)) > MAX_BYTES or response.length:
            raise ValueError("expected exactly one complete failed response")
    finally:
        conn.close()


def _frontend(records, sessions, active):
    """The reserved synthetic sessions never enter production observations or the historical cohort."""
    grouped = {s: [] for s in sessions.values()}
    ownership = {}
    for row in records:
        if row.get("http.req.path") != "/cart/checkout":
            continue
        sid, rid = row.get("session"), row.get("http.req.id")
        if (
            row.get("http.req.method") != "POST"
            or sid not in grouped
            or not isinstance(rid, str)
            or not rid
            or ownership.setdefault(rid, sid) != sid
        ):
            raise ValueError("unscoped frontend event")
        grouped[sid].append(row)
    if len(ownership) != 4:
        raise ValueError("expected four independent checkout request IDs")
    observations = []
    for role in ROLES:
        events = grouped[sessions[role]]
        failed = active and role == ROLES[0]
        sequence = [
            "request started",
            "placing order",
            "request error" if failed else "order placed",
            "request complete",
        ]
        if [r.get("message") for r in events] != sequence or len({r["http.req.id"] for r in events}) != 1:
            raise ValueError("checkout sequence did not close")
        last = events[-1]
        code, elapsed = last.get("http.resp.status"), last.get("http.resp.took_ms")
        if (
            type(code) is not int
            or code != (500 if failed else 200)
            or type(elapsed) is not int
            or not 0 <= elapsed <= 9000
        ):
            raise ValueError("inconsistent checkout response")
        if failed:
            end = _ns(last.get("timestamp"))
            if end is None or not _card_error(events[-2], last, end):
                raise ValueError("failed response did not match the refusal on this request")
        observations.append({"status": code, "http_ms": elapsed})
    return observations


def _rpc(records, users, active):
    """Verify each cart independently, even when processing is concurrent."""
    expected = {uid: [] for uid in users}
    emails = 0
    for row in records:
        if row == {"method": "emailservice.SendOrderConfirmation", "status": "OK"}:
            emails += 1
            continue
        uid = row.get("session")
        if type(uid) is not int or uid not in expected:
            raise ValueError("unscoped fixture operation")
        expected[uid].append({k: v for k, v in row.items() if k != "session"})
    if emails != 4 - int(active):
        raise ValueError("wrong number of confirmations")
    for i, uid in enumerate(users):
        failed = active and not i
        events = [
            {"method": "cartservice.GetCart", "status": "OK", "lines": 1},
            {"method": REFUSAL, "status": "Code(400)" if failed else "OK"},
        ]
        if not failed:
            events.append({"method": "cartservice.EmptyCart", "status": "OK"})
        events.append({"method": "cartservice.GetCart", "status": "OK", "lines": int(failed)})
        if expected[uid] != events or any(type(r.get("lines", 0)) is not int for r in expected[uid]):
            raise ValueError("unexpected charge, clear or contents for this order")


def _gate(rows, cohort, observations, mode):
    if (
        len(rows) != len(ROLES)
        or {r.get("role") for r in rows} != set(ROLES)
        or any(
            set(r) != {"role", "cohort", "mode", *GATE}
            or r["cohort"] != cohort
            or r["mode"] != mode
            or any(type(r[key]) is not int or r[key] < 0 for key in GATE)
            for r in rows
        )
    ):
        raise ValueError("unmatched payment measurements")
    by_role = {r["role"]: r for r in rows}
    return [
        {**obs, **{k: by_role[role][k] for k in GATE}} for role, obs in zip(ROLES, observations, strict=True)
    ]


def _size(path):
    return path.stat().st_size if path.exists() else 0


def _prepare(port, events, sessions, used):
    users = []
    for sid in sessions.values():
        offset = _size(events)
        cart_race._post(port, sid, quantity=1)
        if cart_race._cart(port, sid) != 1:
            raise ValueError("incorrect initial quantity")
        rows = post_order._rows(events, offset)
        uid = rows[0].get("session")
        if (
            type(uid) is not int
            or uid <= 0
            or uid in used
            or rows
            != [
                {"method": "cartservice.AddItem", "status": "OK", "session": uid},
                {"method": "cartservice.GetCart", "status": "OK", "session": uid, "lines": 1},
            ]
        ):
            raise ValueError("unexpected or reused synthetic cart")
        used.add(uid)
        users.append(uid)
    return users


def wave(root, port, pool, used, arm, *, expired=False, owners=False, field=None):
    """Exactly one wave of four orders, across four new sessions."""
    if type(owners) is not bool or arm not in (*ARMS, None) and not (owners and arm in OWNER_ARMS):
        raise ValueError("invalid condition")
    if field is not None and (not owners or field not in FIELD):
        raise ValueError("invalid field condition")
    mode = arm if not field else f"{arm}+{FIELD[field]}"
    cohort = secrets.token_hex(6)
    sessions = {role: f"b05e0001-{role}-4abc-8def-{cohort}" for role in ROLES}
    front, events, gate, control = (
        root / name for name in ("front.log", "events.jsonl", "gate.jsonl", "probe.control")
    )
    users = _prepare(port, events, sessions, used)
    i, j, k = map(_size, (front, events, gate))
    if control.exists() or control.is_symlink():
        raise ValueError("expected a clean control directory")
    active = bool(arm and not expired)
    if arm:
        with control.open("x", encoding="ascii") as stream:
            stream.write(f"{mode} {int(time.time()) - (61 if expired else 0)}")
    try:
        jobs = [
            pool.submit(_rejected if active and role == ROLES[0] else cart_race._post, port, sid)
            for role, sid in sessions.items()
        ]
        for future in jobs:
            future.result()
    finally:
        if arm:
            control.unlink(missing_ok=True)
    for role, sid in sessions.items():
        if cart_race._cart(port, sid) != int(active and role == ROLES[0]):
            raise ValueError("unexpected final cart")
    observations = _frontend(post_order._rows(front, i), sessions, active)
    _rpc(post_order._rows(events, j), users, active)
    if not active:
        if _size(gate) != k:
            raise ValueError("inactive control affected an order")
        return observations
    rows = _gate(post_order._rows(gate, k), cohort, observations, mode)
    if field is None:
        validate(arm, rows, owners=owners)
    return rows


def _band(value, slow, *, scale=1):
    if slow:
        return LATE * scale <= value <= 320 * scale
    return 0 <= value <= EARLY * scale


def validate(arm, rows, *, owners=False):
    """Reject partial cohorts, missing interventions or timing pollution instead of scoring them."""
    if (
        type(owners) is not bool
        or (arm not in ARMS and not (owners and arm in OWNER_ARMS))
        or not isinstance(rows, list)
        or len(rows) != 4
    ):
        raise ValueError("invalid wave")
    shared, delayed, own = (bit == "1" for bit in arm[1:])
    for idx, row in enumerate(rows):
        if (
            not isinstance(row, dict)
            or set(row) != {"http_ms", "status", *GATE}
            or any(type(v) is not int or v < 0 for v in row.values())
            or row["status"] != (200 if idx else 500)
        ):
            raise ValueError("invalid payment observation")
        # H reserves the permit independently, even when refusal processing is fast.
        blocked = bool(idx and shared and (arm in OWNER_ARMS or delayed))
        waiting = bool(idx and own)
        slow = blocked or waiting if idx else delayed
        barrier, slot, independent, total = (row[key] for key in GATE)
        if (
            barrier > EARLY * 1000
            or max(slot, independent) > total
            or not idx
            and (slot != 0 or independent != 0)
            or not waiting
            and independent != 0
            or not _band(slot, blocked, scale=1000)
            or not _band(independent, waiting, scale=1000)
            or not _band(total, slow, scale=1000)
            or not _band(row["http_ms"], slow)
            or not -1000 < row["http_ms"] * 1000 - barrier - total <= EARLY * 1000
        ):
            raise ValueError("timing or intervention outside the experiment bands")


def verify(source, repeats, *, owners=False, field=None):
    if field is not None:
        if owners is not False or type(field) is not str or field not in FIELD:
            raise ValueError("choose one field profile or calibrated owners")
        owners = True
    if type(owners) is not bool or type(repeats) is not int or not 1 <= repeats <= 25:
        raise ValueError("choose 1 to 25 replicates per setting")
    conditions = (*ARMS, *OWNER_ARMS) if owners else ARMS
    expiration_checks = ("G111", "H111") if owners else ("G111",)
    trials, used = [], set()
    batch = secrets.token_hex(8) if field else None
    with TemporaryDirectory(prefix="boutique-refusal-") as folder:
        root = Path(folder).resolve() / "tmp"
        upstream.copy_sources(root, source)
        runtime.offline_build(root, refusal_gate=True)
        control, events = root / "probe.control", root / "events.jsonl"
        with runtime.services(root, control, events) as url, ThreadPoolExecutor(4) as pool:
            host, port = _target(url, True)
            if host != "127.0.0.1":
                raise ValueError("expected a disposable loopback endpoint")
            wave(root, port, pool, used, None)
            for iteration in range(repeats):
                order = list(conditions)
                secrets.SystemRandom().shuffle(order)
                run = {}
                for arm in order:
                    rows = wave(root, port, pool, used, arm, owners=owners, field=field)
                    if field:
                        # Keep the origin on the page. No session IDs or request IDs leave the lab.
                        run[arm] = {"source": f"{batch}/{field}/{iteration}/{arm}", "rows": rows}
                    else:
                        run[arm] = rows
                restored = wave(root, port, pool, used, None)
                if not field and any(r["http_ms"] > EARLY for r in restored):
                    raise ValueError("recovery too slow")
                trials.append({arm: run[arm] for arm in conditions})
            for mode in expiration_checks:
                expired = wave(root, port, pool, used, mode, expired=True, owners=owners, field=field)
                if not field and any(r["http_ms"] > EARLY for r in expired):
                    raise ValueError("expired control too slow")
    if len(used) != 4 * (1 + len(expiration_checks) + (len(conditions) + 1) * repeats):
        raise ValueError("unexpected number of synthetic orders")
    result = {"revision": upstream.REVISION, "orders": len(used), "trials": trials}
    if field:
        return {"version": 3, "batch": batch, "profile": field, **result}
    return {"version": 2 if owners else 1, **result}


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--source", type=Path, required=True, help="local root of the pinned checkout")
    parser.add_argument("--repeats", type=int, default=4)
    parser.add_argument("--out", type=Path, required=True, help="new directory, created after all checks pass")
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--field", choices=FIELD, help="score all timings; optionally delay one successful order")
    mode.add_argument("--owners", action="store_true", help="include independent background permit holders")
    args = parser.parse_args(argv)
    if args.out.exists() or args.out.is_symlink():
        parser.error("use a new output directory")
    data = verify(args.source, args.repeats, owners=args.owners, field=args.field)
    args.out.mkdir(parents=True)
    with (args.out / "trials.json").open("x", encoding="utf8", newline="\n") as stream:
        json.dump(data, stream, allow_nan=False, indent=2)
        stream.write("\n")
    print(f"Validated {data['orders']} simulated orders across {len(data['trials'])} blocks.")


if __name__ == "__main__":
    main()
