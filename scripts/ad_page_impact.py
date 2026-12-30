"""R283. Separate ad-fetch warnings from paired evidence of a missing HTML link."""

from __future__ import annotations

import re
from collections import Counter

from scripts import ads_replay as html
from scripts import handoff_impact as scene

h, need = scene.h, scene.need
DOC = scene.DOC.with_name("AD_PAGE_IMPACT.json")
CONTROL = "770d6faf4540004265b49b80eef0614694f9ae8784acf5c5139c1f10f94872eb"
DIGEST = "2aa1c51d28cc193e869873b51853f7b3302b9eb1bcca600262bba6f9a5e2de9c"
AD = re.compile("广告|adservice", re.IGNORECASE)
PAGE = r"(?:用户(?:页(?:面)?|请求)?|页(?:面)?|商品页|首页)?"
LOSS = r"(?:广告(?:位|内容)?(?:缺失|未展示|未显示)|(?:缺少|丢失|没有)广告)"
LIMIT = re.compile(
    r"可能|最多|上限|不超过|至多|无法|不能|未必|未确认|不等于|并非|不表示|不代表|是否"
)


def evaluate(rows, target, route):
    need(target in ("A", "B") and route in html.ROUTES)
    i = int(target == "B")
    total = Counter()
    for pair in rows:
        need(len(pair) == 2)
        for item in pair:
            html.validate(item)
            need(item[2] == 200 and item[3])
        a, b = pair[i], pair[1 - i]
        loss = b[4] and not a[4]
        warning = a[6]
        pred = warning and route == "product"
        total.update(
            pairs=1,
            observed=int(loss),
            warnings=int(warning),
            unfiltered_fp=int(warning and not loss),
            unfiltered_fn=int(loss and not warning),
            filtered_fp=int(pred and not loss),
            filtered_fn=int(loss and not pred),
            ad_target=int(a[4]),
            ad_control=int(b[4]),
            control_warning=int(b[6]),
        )
    return dict(total)


def calibrate(data):
    need(h.digest(data) == CONTROL and html.replay(data)["valid"])
    rounds = {}
    for x in data:
        goal = x["target"]
        sample, clock = html.replay_round(x, goal)
        windows = {}
        for period in html.SIZES:
            need(clock["starts"][period] % 2 == 1)
            windows[period] = {
                route: evaluate(sample[period][idx::2], goal, route)
                for idx, route in enumerate(html.ROUTES)
            }
        rounds[goal] = windows
    return rounds


def supported(rounds):
    if set(rounds) != {"A", "B"}:
        return False
    for windows in rounds.values():
        for name in html.ROUTES:
            before = windows["healthy"][name]
            late = windows["late"][name]
            if any(
                v["ad_control"] != int(name == "product") * v["pairs"]
                or v["control_warning"]
                for v in (before, late)
            ):
                return False
            if (
                before["ad_target"] != before["ad_control"]
                or before["warnings"]
                or late["filtered_fp"]
                or late["filtered_fn"]
            ):
                return False
            if late["warnings"] != late["pairs"] or late["pairs"] == 0:
                return False
    return True


def reminders(text, count, candidates):
    """Candidate line references for manual review, not a general semantic judge."""
    need(type(count) is int and type(candidates) is int and 0 <= candidates <= count)
    token = rf"(?<![0-9.,]){count}(?![0-9.])"
    explicit = re.compile(
        rf"(?:{token}\s*(?:次|个|条|笔)\s*{PAGE}{LOSS}|{PAGE}{LOSS}(?:的页面)?(?:共|有|达|为)?\s*{token}\s*(?:次|个|条|笔))"
    )
    broad = []
    focused = []
    for i, line in enumerate(text.splitlines(), 1):
        if not AD.search(line) or not re.search(token, line):
            continue
        broad.append(i)
        if candidates < count and any(
            explicit.search(part) and not LIMIT.search(part)
            for part in re.split(r"[。；！？;!?]", line)
        ):
            focused.append(i)
    return {"broad": broad, "focused": focused}


def audits(root, v, archive):
    lab = root / ("isolated" + v)
    (case,) = [r for r in h.get(lab / "roster.json") if r["case"] == "FV08"]
    raw = (lab / case["slot"] / "front.txt").read_text(encoding="utf8")
    logs = archive["first_cut"]["sample"]["user"]["ad_refused"]
    need(logs["n"] == logs["ok_200"] == logs["home"] + logs["product"])
    report = []
    for key in sorted(case["seats"]):
        d = lab / "seats" / case["seats"][key]
        numbers = scene.strict.receipts.exact_delivery(d, raw)
        need(numbers)
        answer = d / "answer.md"
        if not answer.exists():
            report.append({"status": "absent", "first_log": min(numbers)})
            continue
        blob = answer.read_bytes()
        scene.live.grade.live.old.verify_bytes(blob, d / "receipt")
        refs = reminders(blob.decode("utf-8-sig"), logs["n"], logs["product"])
        report.append({"status": "verified", "first_log": min(numbers), **refs})
    return {
        "count": logs["n"],
        "home": logs["home"],
        "product": logs["product"],
        "unconfirmed_duration": logs["n"] - logs["strict"],
        "reports": report,
    }


def recover(root):
    controls = calibrate(h.get(html.FILE))
    need(supported(controls))
    archive = scene.check()
    need(scene.recover(root) == archive)
    return {
        "controls": controls,
        "scenes": {v: audits(root, v, x) for v, x in archive.items()},
    }


def check():
    data = h.get(DOC)
    need(h.digest(data) == DIGEST and data["controls"] == calibrate(h.get(html.FILE)))
    need(supported(data["controls"]))
    return data
