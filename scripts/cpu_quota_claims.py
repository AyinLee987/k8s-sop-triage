"""Offline check of explicit 100 ms CPU budgets. No inference about request latency."""

from __future__ import annotations

import argparse
import csv
import json
import re
from dataclasses import dataclass
from decimal import Decimal
from pathlib import Path

from scripts.harness_session import digest, get
from scripts.health_exclusions import original

PAPER = Path(__file__).resolve().parents[1] / "docs" / "CPU_QUOTA_CLAIMS.csv"

# Separate the literal budget from nearby CPU usage, wait times and percentages.
# Deliberately skip slash-pairs and unsupported syntax.
BUDGET = re.compile(
    r"每个? *100 *ms *(?:CFS *)?(?:周期 *)?(?:只有|只给|有|可用|给) *"
    r"(?:\*\*)?(?P<claimed>[0-9]{1,4}(?:\.[0-9]{1,4})?) *ms(?:\*\*)? *"
    r"(?:CPU *(?:时间|配额)?|配额)(?=$|[，,。；;、\s])"
)
LIMIT = re.compile(
    r"(?i:CPU *(?:limit|限额|上限)) *(?:为|是|=|:|：)? *"
    r"(?:(?:从 *)?(?:\*\*)?[1-9][0-9]* *m *(?:降到|降至|砍到|改成|→|->) *)?"
    r"(?P<limit>[1-9][0-9]{0,5}) *m(?![a-zA-Z0-9./])(?:\*\*)?"
    r"(?:（request *[0-9]+m→[0-9]+m）)?",
)
RESTATE = re.compile(r"(?:^|[。：:；;，,\s])([1-9][0-9]*) *m *= *$")
LINK = re.compile(r" *(?:，|,|=|即|等于)? *(?:等于)? *")
DOUBT = re.compile(
    r"合计|总[计量和]|Pod *级|假[设如]|若|如果|例如|假使|可能|约|左右|大约|上下|估[计算]|"
    r"引[用述]|声称|据说|原[文话]|错[误了]|更正|修正|撤[回销]|应为|"
    r"并非|不是|不对|不成立|[“”「」『』~≈？?]|(?:^|\n) *>|\b(?:if|suppose|wrong|pod)\b",
    re.IGNORECASE,
)


@dataclass(frozen=True)
class Check:
    start: int
    end: int
    limit_m: int
    claimed_ms: Decimal

    @property
    def nominal_us(self):
        return self.limit_m * 100

    @property
    def mismatch(self):
        return self.claimed_ms * 1000 != self.nominal_us


def scan(text):
    """Yield candidates with exact character offsets in one decoded reply."""
    for candidate in BUDGET.finditer(text):
        start = candidate.start()
        split = text.rfind("\n\n", 0, start)
        left = max(split + 2 if split >= 0 else 0, start - 176)
        prefix = text[left : candidate.start()]
        limits = list(LIMIT.finditer(prefix))
        if len(limits) != 1:
            continue
        match = limits[0]
        m = int(match["limit"])
        if m < 10:
            continue
        link = prefix[match.end() :]
        if not LINK.fullmatch(link):
            repeated = RESTATE.search(link)
            if not repeated or int(repeated[1]) != m:
                continue
            # Require an unambiguous local restatement of a single limit.
            if re.search(
                r"[0-9] *m\b|request|用量|请求|另一个|另一|总共|限额|limit|上限|[a-zA-Z0-9_-]+ *容器",
                link[: repeated.start()],
                re.IGNORECASE,
            ):
                continue
        line = text.rfind("\n", 0, left + match.start()) + 1
        window = text[max(line, left) : candidate.end() + 48]
        if DOUBT.search(window) or re.search(
            r'["\x27]\s*(?:CPU|[0-9]+m *=)|合算|汇总|总共|大概|假定|约为|引用|摘录|按请求|实际用量|实测用量|使用量|约等于|每次请求',
            window,
        ):
            continue
        if re.search(r"(?:更正|撤回|修正|算错|前述有误)", text[candidate.end() :]):
            continue
        yield Check(
            candidate.start("claimed"),
            candidate.end("claimed"),
            m,
            Decimal(candidate["claimed"]),
        )


def read():
    with PAPER.open(encoding="utf-8", newline="") as f:
        return list(csv.DictReader(f))


def audit(rows, root=None):
    papers = original()
    by_key = {}
    for r in rows:
        key = tuple(int(r[k]) for k in ("paper", "turn", "start"))
        i, j, x = key
        if not (
            0 <= int(r["from"]) < x
            and int(r["m"]) >= 10
            and re.fullmatch(r"\d+(?:\.\d+)?", r["ms"])
        ):
            raise ValueError("invalid formula")
        if key in by_key or not (
            1 <= i <= len(papers) and 1 <= j <= int(papers[i - 1]["turns"]) and x >= 0
        ):
            raise ValueError("invalid position")
        if not (
            re.fullmatch(r"[0-9a-f]{64}", r["anchor"])
            and r["prior"] in ("0", "1")
            and r["retained"] in ("0", "1")
        ):
            raise ValueError("invalid reading")
        by_key[key] = r
    matched = {}
    if root is not None:
        for i, ref in enumerate(papers, 1):
            raw = get(root / f"paper-{i:02}.json")
            if digest(raw) != ref["prose_hash"]:
                raise ValueError("changed source")
            for turn, text in raw.items():
                for check in scan(text):
                    matched[i, int(turn), check.start] = check
            for (n, j, x), r in by_key.items():
                if i != n:
                    continue
                text = raw[str(j)]
                end = x + len(r["ms"])
                snippet = text[int(r["from"]) : end]
                if text[x:end] != r["ms"] or digest(snippet) != r["anchor"]:
                    raise ValueError("unbound formula")
        if matched.keys() - by_key.keys():
            raise ValueError("unreviewed extraction")
    reports = set()
    errors = set()
    flags = 0
    for key, r in by_key.items():
        expected = Check(key[2], key[2] + len(r["ms"]), int(r["m"]), Decimal(r["ms"]))
        if root is not None and matched.get(key) != (
            expected if r["found"] == "1" else None
        ):
            raise ValueError("extraction changed")
        if r["found"] not in ("0", "1") or r["object"] != "frontend":
            raise ValueError("invalid readout")
        reports.add((key[0], r["object"], expected.limit_m, expected.claimed_ms))
        if expected.mismatch:
            errors.add(key[0])
            flags += int(r["found"])
    return {
        "papers": len(papers),
        "complete": len(rows),
        "unique": len(reports),
        "read": sum(int(r["found"]) for r in rows),
        "wrong_papers": sorted(errors),
        "flags": flags,
        "new_errors": sorted(
            {int(r["paper"]) for r in rows if r["prior"] == "0"} & errors
        ),
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--root", type=Path)
    print(json.dumps(audit(read(), parser.parse_args().root)))


if __name__ == "__main__":
    main()
