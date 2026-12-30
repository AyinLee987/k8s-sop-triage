"""R284. Which report error comes first as previously verified claims are fixed?"""

from __future__ import annotations

from random import Random

from scripts import monitor_quota_edit as edit

m = edit.batch
h, need = m.h, m.need
SEED = 2026123284
SIGN = "6ed2fcc1d4fe231ae5cc79f7371457decef1d0ca55ba643c29c025fdf6ff0bc0"
ARMS = ("open", "check")
OTHERS = ("FL04-r1", "FV02-r3")
SCOPE = ("original", "table", "both")
LINES = {m.FOCUS: (45, 70, 73), OTHERS[0]: (72,), OTHERS[1]: (84,)}
REMINDER = "额外核对两点。统计结论所用的样本范围是否一致？数量与单位之间的换算是否成立？仍需按同一标准检查其他问题。"


def variants():
    return [
        (k, i, j)
        for k, rows in LINES.items()
        for i in range(3 if k == m.FOCUS else 1)
        for j in range(len(rows) + 1)
    ]


def anchors(key):
    need(key in variants())
    k, i, j = key
    scope = (23, 27) if k == m.FOCUS else ()
    quota = LINES[k]
    return scope[i:] + quota[j:], scope[:i] + quota[:j]


def plan():
    rng = Random(SEED)
    jobs = []
    for rep in (1, 2):
        keys = variants()
        rng.shuffle(keys)
        for key in keys:
            jobs.extend([*key, arm, rep] for arm in rng.sample(ARMS, 2))
    return m.live.numbered(jobs)


def papers():
    docs = edit.originals()
    labels = edit.labels(docs)
    inputs = m.sources(controls=OTHERS)
    need({k: tuple(v[0] for v in ops) for k, ops in labels.items()} == LINES)
    out = {}
    for key in variants():
        k, i, j = key
        p = inputs[k, SCOPE[i] if k == m.FOCUS else "control"]
        text = edit.apply_edits(p["text"], labels[k][:j])
        differences = {
            n
            for n, (a, b) in enumerate(
                zip(docs[k].splitlines(), text.splitlines(), strict=True), 1
            )
            if a != b
        }
        need(differences == set(anchors(key)[1]))
        out[key] = {**p, "text": text}
    return out


def prompt(p, arm):
    need(arm in ARMS)
    body = m.prompt(p, "C")
    need(body.startswith(m.INSTRUCTION + "\n"))
    if arm == "check":
        body = body.replace(m.INSTRUCTION, m.INSTRUCTION + "\n" + REMINDER, 1)
    h.safe(body)
    return body


def prepare():
    jobs = plan()
    data = papers()
    prompts = {j: prompt(data[tuple(x[:3])], x[3]) for j, x in jobs.items()}
    need(len(jobs) == 64 and len(set(prompts.values())) == 32)

    def decode(j, x):
        return m.inspect(data[tuple(jobs[j][:3])]["text"], x)

    return m.live.Stage(h.EXECUTOR, m.SHAPE, jobs, prompts, decode)


def execute(root, *, run=False):
    stage = prepare()
    need(h.digest(stage.seal()) == SIGN and stage.model == "gpt-6.2-sol")
    folder = root / "survivors284a"
    if run:
        folder.mkdir()
    rows = m.sessions.execute(stage, folder, run)
    need({p.name for p in folder.iterdir() if p.is_dir()} == stage.jobs.keys())
    need(
        sum(p.stat().st_size for p in folder.rglob("*") if p.is_file()) < 128 * 1024**2
    )
    return m.sessions.project(rows)
