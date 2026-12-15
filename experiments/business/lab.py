"""Generate blind cart-consistency tasks using the real Online Boutique v0.10.3 checkout flow."""
from __future__ import annotations

import argparse
import json
from pathlib import Path
import secrets
from tempfile import TemporaryDirectory
import time

from triage.business_probe import run_once
from .runtime import build, services
from .upstream import HERE, REVISION, prepare

CASES = json.loads((HERE / "cases.json").read_text(encoding="utf-8"))
PROMPT = (
    "合成用户完成一次加购、下单并回看购物车。根据页面检查与本次完整的购物车 RPC、模拟扣款和邮件调用记录，"
    "判断购物车是否符合预期。若异常，指出最窄的可证位置、机制和支持的事件编号，说明仍不能确定的细节。"
    "会话编号只在本次调用记录内有效。"
)


def _evidence(records: list[dict]) -> list[dict]:
    """Allowlist fields and rekey sessions independently for every order, including controls."""
    sessions = {}
    evidence = []
    for index, item in enumerate(records, 1):
        event = {"event": index, "method": item["method"], "status": item["status"]}
        if "session" in item:
            session = item["session"]
            if type(session) is not int or session < 1:
                raise ValueError("invalid session alias")
            event["session"] = sessions.setdefault(session, len(sessions) + 1)
        if "lines" in item:
            event["lines"] = item["lines"]
        evidence.append(event)
    return evidence


def _verify(case: str, probe, rpc: list[dict]):
    """An injected anomaly counts only if both user impact and RPC signature agree."""
    healthy = case == "B00"
    expected = "ok" if healthy else "violation"
    checks = {"cart_contents": "pass", "display_total": "pass", "cart_cleared": "pass" if healthy else "fail"}
    if (probe.status, probe.stage, probe.checks, probe.http_status) != (expected, "done", checks, 200):
        raise RuntimeError(f"{case}: unexpected observation {probe.status}/{probe.stage}/{probe.reason}")

    def cart(lines):
        return ("cartservice.GetCart", "OK", 1, lines)

    expected_calls = [cart(0), ("cartservice.AddItem", "OK", 1, None), cart(1), cart(1),
                      ("paymentservice.Charge", "OK", None, None)]
    if case != "B01":
        expected_calls.append(("cartservice.EmptyCart", "FailedPrecondition" if case == "B03" else "OK",
                               2 if case == "B02" else 1, None))
    expected_calls.extend([("emailservice.SendOrderConfirmation", "OK", None, None), cart(0 if healthy else 1)])
    actual = [(e["method"], e["status"], e.get("session"), e.get("lines")) for e in rpc]
    if actual != expected_calls:
        raise RuntimeError(f"{case}: RPC sequence differs from the expected intervention")


def exercise(url: str, control: Path, events: Path) -> dict:
    """Always disarm after each case. Test recovery on a fresh session against the same processes."""
    def observe(case):
        start = events.stat().st_size
        result = run_once(url, sandbox=True)
        with events.open("rb") as log:
            log.seek(start)
            rpc = _evidence([json.loads(line) for line in log])
        _verify(case, result, rpc)
        return {"prompt": PROMPT, "checks": result.checks, "rpc": rpc}

    if control.exists():
        raise FileExistsError(control)
    observe("B00")
    tasks = {}
    cases = list(CASES)
    secrets.SystemRandom().shuffle(cases)
    for case in cases:
        try:
            if case != "B00":
                with control.open("x", encoding="ascii") as stream:
                    stream.write(f"{case} {int(time.time())}")
            tasks[case] = observe(case)
        finally:
            control.unlink(missing_ok=True)
        observe("B00")

    # Both runtimes must independently ignore an expired intervention.
    for case in ("B01", "B03"):
        try:
            with control.open("x", encoding="ascii") as stream:
                stream.write(f"{case} {int(time.time()) - 61}")
            observe("B00")
        finally:
            control.unlink(missing_ok=True)
    return tasks


def _write(path, data):
    with path.open("x", encoding="utf-8") as out:
        json.dump(data, out, ensure_ascii=False, indent=2)
        out.write("\n")


def export(tasks: dict, out: Path):
    """Only tasks/<id>/ should cross into an agent's environment, never the parent directory."""
    if set(tasks) != set(CASES):
        raise ValueError("incomplete lab run")
    out.mkdir(parents=True, exist_ok=False)
    private = out / "private"
    private.mkdir(mode=0o700)
    answers = {}
    for case, task in tasks.items():
        key = secrets.token_hex(12)
        folder = out / "tasks" / key
        folder.mkdir(parents=True)
        _write(folder / "task.json", task)
        answers[key] = {"case": case, **CASES[case]}
    _write(private / "answers.json", {"upstream": REVISION, "answers": answers})


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", choices=("prepare", "verify"))
    source = parser.add_mutually_exclusive_group(required=True)
    source.add_argument("--source", type=Path, help="v0.10.3 source root with unmodified LF bytes")
    source.add_argument("--fetch", action="store_true", help="download pinned source files from GitHub")
    parser.add_argument("--out", required=True, type=Path, help="fresh destination, never overwritten")
    args = parser.parse_args()
    if args.out.exists():
        parser.error("destination must not exist")
    if args.action == "prepare":
        prepare(args.out, args.source)
        print(f"Prepared {REVISION} with guarded cart interventions")
        return
    with TemporaryDirectory(prefix="boutique-cart-") as d:
        root = Path(d).resolve() / "lab"
        prepare(root, args.source)
        build(root)
        control = root / "probe.control"
        events = root / "events.jsonl"
        with services(root, control, events) as url:
            tasks = exercise(url, control, events)
    export(tasks, args.out)
    print(f"Verified {len(tasks)} blind tasks, fresh-session recovery after each, and both TTL guards.")


if __name__ == "__main__":
    main()
