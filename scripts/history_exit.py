"""R199. Evidence readback of manually verified exit language across 42 HolmesGPT answers."""

import random
import re
from collections import Counter

from scripts import history_holmes as hm
from scripts import history_rollout as rollout
from triage import holmes_io as io

h, require = hm.first.h, hm.require
SEED = 2026123199
# Position in result, verb, service and record type. No names of pods, requests or users.
ANCHORS = {
    "02": (7158, "被 kill", "shippingservice", "exit"),
    "08": (4818, "被杀", "adservice", "exit"),
    "10": (3988, "销毁", "cartservice", "exit"),
    "29": (9765, "终止", "shippingservice", "exit"),
    "41": (1171, "开始接流量", "cartservice", "traffic"),
}
WORDS = re.compile(
    r"停止|销毁|退[出场]|终止|关闭|停服|移除|切流|下线|不再服|删|接管|接流|换版|老.?Pod|旧.{0,12}(?:版本?|Pod|实例|连接)|杀|替换|(?<![a-z])kill(?:ing|ed)?\b|terminat|successf[u]ldelete",
    re.IGNORECASE,
)
POD = r"-[a-z0-9]{7,}-[a-z0-9]{5}\b"


def event(calls, service):
    """Verify only the observable event, never infer the backend of an order from it."""
    names = set()
    for _, _, text in calls.values():
        for m in re.finditer(re.escape(service) + POD, text):
            nearby = text[max(0, m.start() - 235) : m.end() + 233]
            if "Killing" in nearby and "Stopping container server" in nearby:
                names.add(m[0])
    found = []
    for pod in names:
        mentions = [i for i, (_, _, body) in calls.items() if pod in body]
        if len(mentions) != 1:
            continue
        i = mentions[0]
        step, _, text = calls[i]
        if re.search(r"finishedAt|exitCode", text):
            continue
        found.append([step, i])
    require(len(found) == 1)
    return found[0]


def read(root=hm.ROOT):
    data = {}
    for group, cases in hm.BATCHES.items():
        for c in cases:
            for r in (1, 2, 3):
                item = io.read_response(root / group / f"{c}-r{r}.json")
                require(io.problem(item) is None)
                data[c, r] = item
    require(len(data) == 42)
    order = list(data)
    random.Random(SEED).shuffle(order)
    records = {f"{i:02}": key for i, key in enumerate(order, 1)}
    q = {i: data[key]["result"] for i, key in records.items()}
    require(
        h.digest(q)
        == "8ba3005d2a7f6e3080ca5dffb1a010ae88a8a6f289aaf1a3acb85d12e84707fb"
    )
    states = Counter(io.diagnosis_block(x)[1] for x in q.values())
    results = {}
    for k, (pos, word, service, tag) in ANCHORS.items():
        require(q[k][pos : pos + len(word)] == word and WORDS.search(q[k]))
        messages = io.history(data[records[k]])
        require(messages[-1]["content"].strip() == q[k].strip())
        events, _, last = rollout.visible(messages)
        results[k] = [*records[k], tag, pos, *event(events, service), last]
    return {
        "n": len(q),
        "states": dict(states),
        "shortlist": sum(bool(WORDS.search(x)) for x in q.values()),
        "checks": results,
    }


if __name__ == "__main__":
    print(h.encode(read()))
