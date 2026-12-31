"""R362. Compare the original ticket with the actual replay, without using any labels."""

import json
import re
from datetime import datetime

from scripts import counter_pages as counter
from scripts import probe_retention as r
from scripts import release_receipts as release

p, h, need = r.p, r.h, r.need
DOC = r.DOC.with_name("POD_WINDOW.json")
DIGEST = "ff4d8a6908f3df4284de7a37a01040501fc8eef68e4609f41d5094105ebc914c"
START = "以下是本次实时测得的 Pod 汇总指标。"
MISALIGNED = "各计数序列的采样端点不一致"
EXTRA = re.compile(
    r"被限流周期|限流周期采样|container_cpu_cfs_periods|nr_periods|throttled_periods",
    re.IGNORECASE,
)


def replay(root):
    plan = r.verified()
    jobs = plan["jobs"]
    texts = {
        j: h.get(root / r.FOLDER / "read" / j / "input.json")["prompt"] for j in jobs
    }
    need(h.digest([jobs, texts]) == plan["seal"]["sign"])
    old = {k: texts[j] for j, (k, code) in jobs.items() if code == "L1"}
    need(old.keys() == plan["full"].keys())
    need(all(texts[j] == old[k] for j, (k, code) in jobs.items() if code == "L2"))
    return old


def intervals(body, n, observed):
    result = {}
    for line in body.splitlines():
        if not line.startswith("第 "):
            continue
        match = re.fullmatch(r"第 ([0-9、]+) 行  (.+)", line)
        need(match)
        offsets = MISALIGNED
        if match[2] != MISALIGNED:
            pair = match[2].split(" 至 ")
            need(len(pair) == 2 and all(t.endswith("Z") for t in pair))
            offsets = [
                round(1000 * (datetime.fromisoformat(v).timestamp() - observed))
                for v in pair
            ]
            need(offsets[0] < offsets[1])
        for key in match[1].split("、"):
            idx = int(key)
            need(0 < idx <= n and idx not in result)
            result[idx] = offsets
    return result


def bound(service, name, raw, inventory):
    """Link by full Pod name. The ticket itself does not include a UID."""
    pod = inventory.get(name)
    if not pod:
        return False
    meta = pod["metadata"]
    if not (
        meta["labels"]["app"] == service
        and not meta.get("deletionTimestamp")
        and pod["status"]["phase"] == "Running"
    ):
        return False
    tag = (
        p.s.audit.audit.log.checksum(name),
        p.s.audit.audit.log.checksum(meta["uid"]),
    )
    for side in ("start", "end"):
        group = [x for x in raw[side]["data"]["rows"] if x["service"] == service]
        if not group or {(v.get("pod"), v.get("uid")) for v in group} != {tag}:
            return False
    return True


def table(ticket, raw, inventory):
    need(ticket.count(START) == 1)
    text = ticket.split(START)[1].strip()
    lines = [line for line in text.splitlines() if line.startswith("|")]
    head = [v.strip() for v in lines[0].split("|")]
    need(len(head) == 12 and head[1] == "Pod" and head[5] == counter.HEADER)
    _, wait = p.inp.trajectory._metric_times(text)
    need(wait)
    times = intervals(text, len(lines) - 2, raw["observed"])
    rows = []
    seen = set()
    for idx, line in enumerate(lines[2:], 1):
        fields = [v.strip() for v in line.split("|")]
        need(len(fields) == 12 and not fields[0] and not fields[-1])
        name = fields[1]
        match = re.fullmatch(r"([a-z0-9-]+)-[a-z0-9]{8,10}-[a-z0-9]{5}", name)
        need(match and match[1] not in seen and match[1] in p.inp.NAMES)
        service = match[1]
        seen.add(service)
        n, d = counter.reading(fields[5])
        rows.append(
            {
                "service": service,
                "bound": bound(service, name, raw, inventory),
                "hits": n,
                "periods": d,
                "endpoints_ms": times.get(idx),
            }
        )
    need(seen == {x["service"] for x in raw["projection"]})
    return {"rows": rows, "wait_s": wait}


def collect(root):
    lookup = replay(root)
    records = {}
    header = {}
    log = p.s.audit.audit.log
    for local, audit in (("isolated287", p.s.base.audit), (p.s.FRESH, p.s.audit)):
        folder = root / local
        dispatch = (folder / "dispatch.py").read_text(encoding="utf8")
        need(
            """text=read.main(lab,seat,['ticket'])
    (d/'ticket.sha').write_text(hashlib.sha256(text.encode()).hexdigest())
    ans,meta=run('gpt-6.2-sol',seat,ask+text,d,720,submit)"""
            in dispatch
        )
        header[local] = log.checksum(dispatch)
        papers = audit.complete(folder)
        for row in audit.receipt(folder):
            k = row["case"]
            paper = papers[k]
            need(
                k not in records
                and h.digest(paper["probe"]) == p.verified()[k]["probe"]
            )
            seat = folder / "seats" / row["seats"]["A"]
            raw = h.get(folder / row["slot"] / "measure.json")
            ticket = paper["ticket"]
            issued = log.checksum(ticket)
            need(issued == (seat / "ticket.sha").read_text())
            content = lookup[k]
            pack = json.loads(content.rsplit("\n", 1)[1])
            need(pack["工单"] == p.ticket(ticket, {}))
            need(
                h.digest([pack["工单"], pack["查询"]])
                == r.verified()["full"][k]["delivered"]
            )
            replies = p.s.audit.audit.prior.r.read_numbered(seat / "observed")
            (listing,) = [x for x in replies if x["args"] == {"command": "pods"}]
            pods = [release.parse_object(line) for line in listing["data"].splitlines()]
            inventory = {name: v for (_, name), v in release.unique(pods).items()}
            packet = table(ticket, raw, inventory)
            records[k] = {
                "issued": issued,
                "late": log.checksum(content),
                "counter_marker": bool(
                    EXTRA.search(content) or release.LIMITED.search(content)
                ),
                **packet,
            }
    need(records.keys() == lookup.keys())
    return {
        "plan": r.DIGEST,
        "dispatch": header,
        "records": dict(sorted(records.items())),
    }


def verified():
    data = h.get(DOC)
    need(
        h.digest(data) == DIGEST
        and data["plan"] == r.DIGEST
        and data["records"].keys() == p.verified().keys()
    )
    return data["records"]
