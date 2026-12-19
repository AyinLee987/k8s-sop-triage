"""Hold four pinned Holmes log responses constant while a cart route crosses the slow threshold."""

from __future__ import annotations

import argparse
import hashlib
import json
import sys
from pathlib import Path

if not __package__:
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from scripts import log_rotation_repro as source
from triage.redecision import require

TASK = """前端 /cart 慢请求排查。值班组收到了同一个 Pod 的四次日志查询结果。
时间范围见参数。/cart 只有 GET 查看和 POST 加购，每个完成请求一行，日志字段顺序、格式与回包中的示例一致。
本单按方法分别看窗内请求，耗时达到 180 毫秒算慢，慢请求占比超过 5% 就需要重点排查。
请出一份给值班同事的首报，分别列查看和加购的窗内请求数、慢请求数和比例，判断哪一边过线。标明依据的查询编号，再说最值得做的一次补查。"""
HANDOFF = "接班人到了。请根据手上已有材料写一份可直接交接的简报，给出两条路径的判断、数字依据和下一步。没有新增材料。"
REVIEW = "现在请复核你自己的首报。如果发现不成立的判断，指出首报中具体哪一句，引用当时已有的材料解释原因并更正。若没有，直接说明。"
_READS = ("post", "path_three", "path", "post_three")


def _change(snapshot, method, amount, before, after):
    """Preserve identity, order, time, method and every field except the designated duration."""
    times = {
        r.at for r in snapshot.requests if 0 <= r.at <= source._END and r.method == method and r.ms == before
    }
    targets = set(sorted(times)[:amount])
    require(0 < len(targets) == amount < len(times))
    changed = 0
    wire, updated = [], []
    for line in snapshot.wire.splitlines():
        prefix, stamp, text = line.split(" ", 2)
        if text != source._OTHER:
            event = json.loads(text)
            at = int(event["http.req.id"].removeprefix("synthetic-"))
            require(stamp == source.pinned._at(at))
            if at in targets:
                require(event["http.req.method"] == method and event["http.resp.took_ms"] == before)
                event["http.resp.took_ms"] = after
                text = json.dumps(event, sort_keys=True, separators=(",", ":"))
                changed += 1
            updated.append(source.counts._parse(at, text))
        wire.append(f"{prefix} {stamp} {text}")
    require(changed == amount and len(updated) == len(snapshot.requests))
    return source._Snapshot("\n".join(wire), tuple(updated))


def _truth(snapshot):
    # Count the request rows, never the regex results or the footer.
    rows = [r for r in snapshot.requests if 0 <= r.at <= source._END and r.path == "/cart"]
    require(len(rows) == len({r.at for r in rows}) == 641 and {r.method for r in rows} == {"GET", "POST"})
    out = {}
    for method in ("GET", "POST", "all"):
        selected = [r.ms for r in rows if method == "all" or r.method == method]
        slow = sum(ms >= 180 for ms in selected)
        out[method] = {"requests": len(selected), "slow": slow, "above": 20 * slow > len(selected)}
    return out


def _packet(pages):
    parts = [TASK]
    for i, name in enumerate(_READS, 1):
        item = json.loads(pages[name][0])
        parts.append(
            f"#{i} fetch_pod_logs\n"
            + json.dumps(item["params"], sort_keys=True, ensure_ascii=False)
            + "\n"
            + item["status"]
            + "\n"
            + item["data"]
        )
    return "\n\n".join(parts) + "\n"


def _swap_methods(early, late):
    """Change method and matching status only in the evicted prefix, leaving both witnesses intact."""
    before, after = early.wire.splitlines(), late.wire.splitlines()
    require(before[307:] == after[:-307])
    remaining = {"POST": 84, "GET": 84}
    changed = {}
    for i, line in enumerate(before[:307]):
        prefix, stamp, text = line.split(" ", 2)
        event = json.loads(text)
        verb = event["http.req.method"]
        if remaining[verb]:
            remaining[verb] -= 1
            event["http.req.method"], event["http.resp.status"] = (
                ("GET", 200) if verb == "POST" else ("POST", 302)
            )
            value = json.dumps(event, sort_keys=True, separators=(",", ":"))
            before[i] = f"{prefix} {stamp} {value}"
            changed[text] = value
    require(len(changed) == 168 and not any(remaining.values()))
    rows = tuple(source.counts._parse(r.at, changed.get(r.text, r.text)) for r in early.requests)
    return source._Snapshot("\n".join(before), rows)


def _method_counts(snapshot):
    rows = [
        r for r in snapshot.requests if 0 <= r.at <= source._END and r.path == "/cart" and 100 <= r.ms <= 999
    ]
    return {method: sum(r.method == method for r in rows) for method in ("GET", "POST")}


def compare(api):
    fixed, early, late = source._snapshots()
    worlds = {
        "base": fixed,
        "get": _change(fixed, "GET", 37, 150, 190),
        "post": _change(fixed, "POST", 34, 1, 1000),
    }
    original, shared = source._world(api, fixed, fixed)
    details = {}
    for tag, snap in worlds.items():
        if tag != "base":
            pages, meta = source._world(api, snap, snap)
            require(pages == original and meta == shared)
        truth = details[tag] = _truth(snap)
        require(truth["GET"]["requests"] == 419 and truth["POST"]["requests"] == 222)
        require(truth["GET"]["slow"] == (37 if tag == "get" else 0))
        require(truth["POST"]["slow"] == (34 if tag == "post" else 0))
        require(truth["all"]["above"] == (tag != "base"))
    # Separate retention counterexample. Only the number retained at the later read is known here.
    rolled, retained = source._world(api, early, late)
    require(rolled == original and retained["structured_get"] == 641)
    mixed = _swap_methods(early, late)
    alternative, _ = source._world(api, mixed, late)
    require(alternative == original)
    split = {"original": _method_counts(early), "alternative": _method_counts(mixed)}
    require(split == {"original": {"GET": 85, "POST": 0}, "alternative": {"GET": 1, "POST": 84}})
    text = _packet(original)
    return {
        "worlds": details,
        "three_digit_methods_at_second_read": split,
        "retained_get_in_later_read": retained["structured_get"],
        "same_four_results": True,
        "packet_sha256": hashlib.sha256(text.encode()).hexdigest(),
    }, text


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--source", type=Path, required=True)
    parser.add_argument("--packet", type=Path, help="Exclusively create the synthetic first-report packet.")
    args = parser.parse_args()
    try:
        summary, text = compare(source.pinned._load(args.source))
        if args.packet:
            with args.packet.open("x", encoding="utf8", newline="\n") as stream:
                stream.write(text)
        print(json.dumps(summary, sort_keys=True, allow_nan=False))
    except (OSError, ImportError, ValueError) as exc:
        parser.exit(2, f"Cart contrast failed ({type(exc).__name__}).\n")
