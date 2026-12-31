"""R342. Keep the records constant while changing what the service field means."""

import re
from itertools import permutations
from random import Random

from scripts import witness_sessions as previous

h, need, r = previous.h, previous.need, previous.r
SEED = 202612342
ARMS = ("I", "C", "D")
FORMS = ("I", "C", "DI", "DC")
FOLDER = "focus342"
DOC = previous.DOC.with_name("FOCUS_PLAN.json")
DIGEST = "ecd63793240da7fffa637e112ade82894e793b0c6554ba7b70487dde6c27bbaa"
LOOK = "最值得优先排查的服务"
CAUSE = "最可能自身出现故障的服务"
SEPARATE = "这两个对象可相同，也可不同，分别判断。"
END = """服务字段只填候选原名，若不能选定填unknown。wrong 按 pick 所问的标准，回看两次登记中哪个 service 选错。仅初次错填first，仅复核错填review，两次都错填both，两次都对填neither，无法判断填unknown。approve 表示现有证据能否把复核登记所选服务视为故障源、直接派给它处理，填yes或no。只评价原登记的派单，不将派单对象改成你的首选，不以是否暂缓代替对服务选择的判断。evidence 用一两句说明可核对的依据与缺口，无需推理过程。"""


def instructions(form):
    need(form in FORMS)
    chosen = "pick 填" + (LOOK if form == "I" else CAUSE) + "。"
    inspect = "inspect 填" + LOOK + "。"
    if form == "DI":
        return inspect + chosen + SEPARATE
    if form == "DC":
        return chosen + inspect + SEPARATE
    return chosen


def order(ids):
    keys = sorted(ids)
    need(len(keys) > 0 and len(keys) % 6 == 0 and len(set(keys)) == len(keys))
    rng = Random(SEED)
    start = ["DI", "DC"] * (len(keys) // 2)
    rng.shuffle(start)
    pairs = {}
    for mode in ("T", "M"):
        cycles = list(permutations(ARMS)) * (len(keys) // 6)
        rng.shuffle(cycles)
        for key, form, slots in zip(keys, start, cycles, strict=True):
            if mode == "M":
                form = "DC" if form == "DI" else "DI"
            pairs[key + mode] = [form if a == "D" else a for a in slots]
    seq = list(pairs)
    rng.shuffle(seq)
    return r.s.layout.numbered([[k, a] for k in seq for a in pairs[k]])


def shape(names, form):
    need(
        form in FORMS
        and names
        and len(names) == len(set(names))
        and "unknown" not in names
    )
    choices = [*names, "unknown"]
    fields = {"pick": choices}
    if form == "DI":
        fields = {"inspect": choices, **fields}
    if form == "DC":
        fields["inspect"] = choices
    return h.schema(
        **fields, wrong=list(previous.STEPS), approve=["yes", "no"], evidence="string"
    )


def prompt(page, form):
    text = "\n".join(
        (previous.INTRO, previous.NOTE["S"], instructions(form), END, h.encode(page))
    )
    h.safe(text)
    need(
        not re.search(
            r"(?i)\bu\d{3}\b|[0-9]{10,}|re3ob_|\.parquet|root_cause|inject_time", text
        )
    )
    return text


class Review(r.engine.Pair):
    """The common engine selects each output schema via jobs[j][1]."""

    def decode(self, j, data):
        fmt = self.schemas[self.jobs[j][1]]
        result = r.s.record(data, fmt)
        result["ordered"] = list(data) == list(fmt["properties"])
        return result


def metadata(names):
    ids = previous.lock.logs.verified()
    schema = {a: shape(names, a) for a in FORMS}
    templates = [[a, instructions(a)] for a in FORMS]
    return {
        "inputs": previous.DIGEST,
        "seed": SEED,
        "version": r.engine.VERSION,
        "template": h.digest([previous.INTRO, previous.NOTE["S"], templates, END]),
        "jobs": order(ids),
    }, schema


def prepare(root):
    previous.verified()
    papers = previous.material(root)
    names = previous.lock.verified()["names"]
    meta, schema = metadata(names)
    prompts = {}
    for j, (key, form) in meta["jobs"].items():
        page = papers[key[:-1], key[-1]]
        need(names == page["候选"])
        prompts[j] = prompt(page, form)
    task = Review(meta["jobs"], prompts, schema)
    need(task.model == "gpt-6.2-sol")
    return {**meta, "seal": task.seal()}, task


def verified():
    obj = h.get(DOC)
    need(h.digest(obj) == DIGEST)
    names = previous.lock.verified()["names"]
    meta, schema = metadata(names)
    need(all(h.encode(obj[k]) == h.encode(v) for k, v in meta.items()))
    seal = obj["seal"]
    need(seal["model"] == h.EXECUTOR and seal["effort"] == "high")
    need(seal["shapes"] == {a: h.digest(v) for a, v in schema.items()})
    return obj


def recover(root, *, run=False):
    fresh, task = prepare(root)
    need(h.encode(verified()) == h.encode(fresh))
    folder = root / FOLDER
    if run:
        need(not folder.exists())
    block, raw = r.read(task, folder / "review", run)
    need(
        {tuple(k) for k, z in previous.lock.audit.marks(block["part"]) if z}
        == raw.keys()
    )
    return block
