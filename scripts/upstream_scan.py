"""R343. Locate public mentions before submission, without interpreting them as blame."""

import re
from collections import defaultdict

from scripts import preflight_priority as source
from scripts import priority_target as targets
from triage import boutique, holmes_io, trajectory
from triage.redecision import require

h = source.h
DOC = source.DOC.with_name("UPSTREAM_MENTIONS.json")
DIGEST = "a66d1e5bb1d463ed806aacec9a37fdd77c1a2dc462097f2ee0fcee54f2d0165d"
ALIASES = {
    "adservice": ("广告服务", "广告端"),
    "cartservice": ("购物车",),
    "checkoutservice": ("结算服务", "结账服务", "下单服务"),
    "currencyservice": ("货币服务", "汇率服务", "换汇服务"),
    "emailservice": ("邮件服务", "邮箱服务"),
    "frontend": ("前端",),
    "loadgenerator": ("压测服务", "压测器"),
    "paymentservice": ("支付服务",),
    "productcatalogservice": ("商品目录", "目录服务"),
    "recommendationservice": ("推荐服务",),
    "redis-cart": ("Redis", "缓存服务"),
    "shippingservice": ("物流服务", "运费服务", "配送服务"),
}
FENCE = re.compile(r"^\s*([`]{3,}|~{3,})")
COMMAND = re.compile(
    r"^\s*(?:>|[$#]\s+(?:kubectl|curl|helm|docker)\b|(?:kubectl|curl|helm|docker)\s)"
)
QUOTE = re.compile(r"“[^”]*”|「[^」]*」|『[^』]*』|\"[^\"\n]*\"|`[^`\n]*`")


def prose(content):
    """Ignore marked quotations, Markdown code and lines starting with shell commands."""
    lines = []
    fence = None
    for line in content.splitlines():
        match = FENCE.match(line)
        if fence:
            if match and match[1].startswith(fence) and not line[match.end() :].strip():
                fence = None
        elif match:
            fence = match[1]
        elif not COMMAND.match(line):
            lines.append(QUOTE.sub(" ", line))
    return "\n".join(lines)


def mentions(text):
    literal = set(trajectory.services(text))
    folded = text.casefold()
    loose = {
        name
        for name, words in ALIASES.items()
        if any(alias.casefold() in folded for alias in words)
    }
    return literal, loose - literal


def scan(history):
    turns = [m for m in history if m["role"] == "assistant"]
    require(turns and not turns[-1].get("tool_calls"))
    channels = {m: defaultdict(list) for m in ("log", "body", "alias", "todo")}
    spoken, todos = [], []
    for i, msg in enumerate(turns[:-1], 1):
        calls = msg.get("tool_calls")
        require(calls and isinstance(msg.get("content"), str))
        current = {key: set() for key in channels}
        if msg["content"].strip():
            spoken.append(i)
            current["body"], current["alias"] = mentions(prose(msg["content"]))
        for req in calls:
            service = targets.target(req)
            if service:
                current["log"].add(service)
            fn = req["function"]
            if fn["name"] != "TodoWrite":
                continue
            if not todos or todos[-1] != i:
                todos.append(i)
            for item in holmes_io.parse_object(fn["arguments"])["todos"]:
                require(isinstance(item["content"], str))
                for names in mentions(item["content"]):
                    current["todo"].update(names)
        for key, names in current.items():
            require(names <= boutique.SERVICES)
            for service in sorted(names):
                channels[key][service].append(i)
    return {
        "last": len(turns),
        "spoken": spoken,
        "todos": todos,
        "channels": {k: dict(v) for k, v in channels.items()},
    }


def validate(records):
    require(len(records) == 42 and len({k.split("-")[0] for k in records}) == 14)
    require(sum(v["last"] - 1 for v in records.values()) == 784)
    for key, row in records.items():
        require(re.fullmatch(r"F[LV]\d\d-r[123]", key))

        def checked(turns, last=row["last"]):
            require(
                turns == sorted(set(turns))
                and all(type(i) is int and 1 <= i < last for i in turns)
            )

        checked(row["spoken"])
        checked(row["todos"])
        require(set(row["channels"]) == {"log", "body", "alias", "todo"})
        for channel, table in row["channels"].items():
            require(table.keys() <= boutique.SERVICES)
            for times in table.values():
                checked(times)
                require(times)
                if channel != "log":
                    require(
                        set(times)
                        <= set(row["todos" if channel == "todo" else "spoken"])
                    )
    return records


def freeze():
    records = {}
    for _, items in source.inputs():
        for key, raw in items:
            require(key not in records)
            records[key] = scan(source.seal.messages(raw))
    return {
        "manifest": source.DIGEST,
        "aliases": {k: list(v) for k, v in ALIASES.items()},
        "records": validate(dict(sorted(records.items()))),
    }


def verified():
    x = h.get(DOC)
    require(h.digest(x) == DIGEST and x["manifest"] == source.DIGEST)
    require(x["aliases"] == {k: list(v) for k, v in ALIASES.items()})
    return validate(x["records"])
