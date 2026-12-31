"""R362. Report recovered services and errors without equating replays and live answers."""

import json

from scripts import evidence_scope, rpc_result
from scripts import pod_window_score as score
from scripts import pod_window_sessions as s

p, h, need = s.p, s.h, s.need
DOC = s.DOC.with_name("POD_WINDOW_CHECKS.json")
DIGEST = "74f8af5a0175a5f19a7df3874210f814120601d7a30d9e582a6ae45753266784"


def originals():
    early, late = h.get(p.archive.DOC), h.get(p.old.DOC)
    need(h.digest(early) == p.archive.DIGEST and h.digest(late) == p.old.DIGEST)
    claims = {}
    for items, key in ((early["claims"], "task"), (late["data"]["reports"], "job")):
        for row in items:
            k, arm, i = row[key]
            if arm == "original":
                need(i == 1 and k not in claims)
                claims[k] = row["roots"]
    need(claims.keys() == p.verified().keys())
    return claims


def references(refs, rows):
    out = {a: [] for a in "PW"}
    for k, arms in refs.items():
        for code, choices in arms.items():
            for service, n in (choices or {}).items():
                if n >= s.BASE:
                    need(code[0] in out)
                    x = rows[k][n - s.BASE]
                    out[code[0]].append([k, code, service, n, x["service"]])
    return out


def non_pod_refs(refs):
    return {
        k: sorted(
            {
                (n, name)
                for vote in group.values()
                for name, n in (vote or {}).items()
                if n < s.BASE
            }
        )
        for k, group in refs.items()
    }


def recover(root):
    # L, P and W use identical tool and probe pages. Use the verified text of L.
    block = s.execute(root, "all")
    _, refs = s.votes(block, s.verified())
    late = s.source.replay(root)
    sources = {}
    for k, items in non_pod_refs(refs).items():
        packet = json.loads(late[k].rsplit("\n", 1)[1])
        table = {x["号"]: x for x in packet["查询"] + packet["附表"]}
        sources[k] = [evidence_scope.inspect(table[n], name) for n, name in items]
    return assemble(block, sources)


def assemble(block, sources):
    plan = s.verified()
    choices, refs = s.votes(block, plan)
    rows = {k: v["rows"] for k, v in s.source.verified().items()}
    truth = s.r.s.labels(rows)
    results = score.evaluate(choices, truth, rows)
    need(
        non_pod_refs(refs)
        == {k: [(x["ref"], x["name"]) for x in values] for k, values in sources.items()}
    )
    need(len(choices) == 11 and len(block["part"]["records"]) == 66)
    return {
        "plan": s.DIGEST,
        "block": block,
        "cost": rpc_result.cost(block),
        "refs": refs,
        "pod_citations": references(refs, rows),
        "sources": sources,
        "scores": results,
        "original_claims": originals(),
    }


def verified():
    data = h.get(DOC)
    need(h.digest(data) == DIGEST == h.digest(assemble(data["block"], data["sources"])))
    return data


def summary(data):
    print(data["cost"])
    scores = data["scores"]
    truth = s.r.s.labels(p.verified())
    for a, x in scores["arms"].items():
        cpu = [k for k, n in x["stable"] if truth[k][n] == "cpu"]
        print(
            a,
            x["n"],
            "stable",
            len(x["stable"]),
            "cpu",
            cpu,
            "false",
            x["false"],
            "empty",
            len(x["empty"]),
            "invalid",
            len(x["invalid"]),
            "short",
            len(x["short"]),
        )
    print("recovered", scores["recovered"], "other missing", scores["other_missing"])
    print("advance", scores["advance"], scores["checks"])


if __name__ == "__main__":
    summary(verified())
