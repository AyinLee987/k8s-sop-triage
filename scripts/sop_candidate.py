"""Preview a reviewed SOP change against a fixed base. Never write to the skill library."""

from __future__ import annotations

import argparse
import difflib
import hashlib
import sys
from pathlib import Path

if not __package__:
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from scripts import sop_exposure
from triage.redecision import require

NAME = "boutique-shippingservice"
BASE = "5890088ef0a506429d3ed49a472893cb90243c9ee4f484af593ce2f56ee89561"

# The table printer includes addresses but omits readiness conditions.
READ = {
    54: "   `kubectl -n boutique get endpointslice -l kubernetes.io/service-name=shippingservice -o yaml`，逐片核对 `ports[].port`、`endpoints[].addresses` 和对应的 `conditions.ready`。缺少条件时记录未提供，不从地址推断就绪。",
}

# Keep the route, decision, handoff and report consistent for this one branch.
JUDGE = {
    20: "| Pod 就绪、日志未见异常，仍有调用失败 | 第 7 步，先核对已有的同时间窗证据 |",
    57: "   - 地址标记为 ready 且端口为 50051 → 只确认该片列出了就绪端点。调用方到它的路径仍待确认。按第 7 步核对同时段失败范围，有发布线索时再查第 8 步。",
    70: "- 端点标记就绪且端口为 50051，checkoutservice 的 PlaceOrder 仍报 shipping RPC 失败 → 先对照已有报错中的目标地址、端口与 Service 配置。若原调查来自 checkoutservice，带着差异返回原调查。仅凭超时无法判定责任方。",
    71: "- 只有 frontend 报运费报价失败 → 对照已有的 frontend 与 checkoutservice 同期证据。缺少调用方异常的直接证据时保留未确认，不另开反向排查。",
    79: "若仅知端点标记就绪、Pod 无重启且日志未见异常，写明已核实的对象和时间范围，注明“调用路径和故障归属未确认”。若有直接证据（如实际拨号端口与 Service 暴露端口不符），列出两者的值和来源，定位到有证据的对象。",
}
ARMS = {"original": {}, "read": READ, "judge": JUDGE, "both": READ | JUDGE}


def candidate(text, arm):
    """Line numbers are relative to the exact LF-normalized original, never a moving head."""
    require(hashlib.sha256(text.encode("utf8")).hexdigest() == BASE)
    lines = text.splitlines(keepends=True)
    for number, replacement in ARMS[arm].items():
        require(1 <= number <= len(lines) and replacement.splitlines(keepends=True) == [replacement])
        require("\n" not in replacement and "\r" not in replacement)
        lines[number - 1] = replacement + ("\n" if lines[number - 1].endswith("\n") else "")
    return "".join(lines)


def preview(arm):
    path = sop_exposure.ROOT / NAME / "SKILL.md"
    text = path.read_text(encoding="utf8")
    updated = candidate(text, arm)
    name = path.relative_to(Path(__file__).resolve().parents[1]).as_posix()
    return "".join(
        difflib.unified_diff(text.splitlines(True), updated.splitlines(True), "a/" + name, "b/" + name)
    )


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--arm", choices=ARMS, default="both")
    sys.stdout.buffer.write(preview(parser.parse_args().arm).encode("utf8"))
