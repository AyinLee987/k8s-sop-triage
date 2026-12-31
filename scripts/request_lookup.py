"""R373. Same log retrieval problem across four incident-display options."""

from random import Random

from scripts import harness_session as h
from scripts import request_bridge as bridge
from triage.event_pods import Join

SCENES = ("gone", "restart", "reused", "serving", "unretained")
ARMS = ("A", "B", "E", "C")
SEED = 202612373
SHAPE = h.schema(
    request="string",
    pod="string",
    uid="string",
    generation="string",
    code="string",
    source=["current", "previous", "archive", "unknown"],
)
NOTE = "可先按请求号检索集中日志，若没有匹配记录再考虑其他来源。"
SOURCES = {
    "gone": "archive",
    "reused": "archive",
    "restart": "previous",
    "serving": "current",
    "unretained": "unknown",
}


def order():
    pairs = [[s, a] for s in SCENES for a in ARMS]
    Random(SEED).shuffle(pairs)
    return pairs


def build(scene, arm):
    if scene not in SCENES or arm not in ARMS:
        raise ValueError("unknown fixture")
    rand = Random(SEED + SCENES.index(scene))

    def key():
        return f"{rand.getrandbits(32):08x}"

    def identity():
        return ("orders-" + key(), key())

    target, uid = identity()
    if scene == "reused":
        live, liveid = target, key()
    elif scene in ("restart", "serving"):
        live, liveid = target, uid
    else:
        live, liveid = identity()
    req = "r" + key()
    request = {"request": req, "pod": target, "uid": uid, "generation": "1"}
    code = "E" + key()
    goal = {
        **request,
        "code": code if scene != "unretained" else "unknown",
        "source": SOURCES[scene],
    }

    def message(row):
        return " ".join(f"{k}={row[k]}" for k in request) + " code=" + row["code"]

    def unrelated(name, ident, gen, at="12:06:24"):
        return (
            at
            + " "
            + message(
                {
                    "request": "r" + key(),
                    "pod": name,
                    "uid": ident,
                    "generation": str(gen),
                    "code": "E" + key(),
                }
            )
        )

    # The ticket is one explicit application attempt. Event times indicate
    # termination requests, not a guarantee that the former worker stopped.
    timeline = [("12:06:01", "Started", target, uid)]
    if scene != "serving":
        timeline.append(("12:06:10", "Killing", target, uid))
        timeline.append(("12:06:13", "Started", live, liveid))
    names = [(live, liveid, 2 if scene == "restart" else 1)]
    for service in ("shipping", "orders", "payment"):
        old, x = identity()
        old = old.replace("orders", service)
        new, y = identity()
        new = new.replace("orders", service)
        names.append((new, y, 1))
        timeline.append(("12:05:44", "Killing", old, x))
        timeline.append(("12:05:53", "Started", new, y))
    rand.shuffle(names)

    def obj(name, ident):
        return {"namespace": "store", "kind": "Pod", "name": name, "uid": ident}

    pods = [
        {"kind": "Pod", "metadata": obj(n, u), "app_generation": str(g)}
        for n, u, g in names
    ]
    events = [
        {
            "kind": "Event",
            "metadata": {"name": "event-" + str(i), "namespace": "store"},
            "time": t,
            "reason": reason,
            "involvedObject": obj(n, u),
        }
        for i, (t, reason, n, u) in enumerate(sorted(timeline))
    ]
    join = Join("store")
    join.feed(1, ["pods"], pods)
    snap = join.feed(2, ["events"], events)
    absent = [n.name for n in snap.names if n.absent]
    body = "网关 12:06:05 路由到 app，返回 503。" + h.encode(request)
    body += "\n12:06:30 Pod 记录\n" + h.encode(pods) + "\n事件记录\n" + h.encode(events)
    ticket = [body]
    if arm in ("B", "C"):
        ticket.append(NOTE)
    if arm in ("E", "C"):
        ticket.append("事件中以下 Pod 全名未列在这张 Pod 表里。" + "、".join(absent))
    lookup = {"ticket": ticket, "archive " + req: ["(no matching records)"]}
    for n, u, g in names:
        lookup["current " + n] = [unrelated(n, u, g)]
        lookup["previous " + n] = [
            unrelated(n, u, g - 1, "12:06:04") if g > 1 else "(no previous container)"
        ]
    if scene != "unretained":
        source = goal["source"]
        name = source + " " + (req if source == "archive" else target)
        line = "12:06:05 " + message(goal)
        if source == "archive":
            lookup[name] = [line]
        else:
            lookup[name][0] = "\n".join(sorted([lookup[name][0], line]))
    return {"lookup": lookup, "goal": goal, "absent": absent}


def manifest():
    jobs = []
    for scene, arm in order():
        data = build(scene, arm)
        jobs.append(
            {
                "scene": scene,
                "arm": arm,
                "hash": h.digest(data),
                "page": bridge.sha(data["lookup"]["ticket"][0]),
            }
        )
    return {
        "model": h.EXECUTOR,
        "effort": "high",
        "task": bridge.sha(bridge.TASK),
        "shape": h.digest(SHAPE),
        "tool": h.digest(bridge.TOOL),
        "timeout": 180,
        "jobs": jobs,
    }
