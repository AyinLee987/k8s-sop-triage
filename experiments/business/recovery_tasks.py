"""Fixed-evidence choice of one checkout intervention for two traffic slices.

Project only four request timings per source, the three successful orders'
own-wait flags, and an action-to-source map. No labels, expected outcomes,
injection identifiers or decision traces are passed to a reader.
"""

from __future__ import annotations

import argparse
import hashlib
import json
from pathlib import Path

from experiments.business import refusal_field as field
from triage import holmes_io

# Slice specification: recorded baseline plus load profile. One optional
# single-bit reporting fault on the *projected* page, never in a source trial.
# R shortens rejection processing, B releases the background holder.
_DESIGN = (
    ("R", "G111u", "G011u", None),
    ("B", "H111g", "H110u", "2X"),
    ("R", "G110g", "G011s", None),
    ("R", "H111s", "G111u", "2W"),
    ("B", "H110u", "H110u", None),
    ("R", "G011s", "G011u", "1W"),
    ("R", "G110u", "G110g", "2XW"),
    ("B", "H111u", "H111u", None),
    ("R", "G011u", "G111s", "1X"),
    ("R", "G011u", "G011u", None),
    ("B", "H110s", "H111g", "2XW"),
    ("R", "H110u", "G110s", None),
    ("B", "H110g", "H110u", None),
    ("R", "G111u", "G111u", "1X"),
    ("R", "G011s", "G110u", "1XW"),
    ("B", "H111u", "H110u", None),
    ("R", "G110u", "G110u", None),
    ("R", "G111g", "H111s", "2XW"),
)
PROFILES = {"u": "uniform", "g": "gray", "s": "slow"}
CHECKLIST = (2, 4, 6)
RULES = """你要为两个流量组选择同一项结账调整。每题独立，只用本题行。两组基线均慢，每页都是一笔拒付和三笔成功订单，不跨页追踪个人。
X 在该题指缩短拒付处理或释放后台名额。W 指关掉成功单的自身等待。XW 为两项同时做。映射里的数字是本题行号，同一行被复用时没有额外观测。如果基线没有自身等待，关掉它本来就没有变化。
每行依次为 行号 拒付毫秒 成功甲/乙/丙毫秒 甲乙丙自身等待标志。标志中1代表有自身等待，0代表无。基线可信。对照同时满足两点才可用
1. 若X是缩短拒付，做了X的行拒付应不超过80毫秒。其余所有情况拒付应至少180毫秒。
2. 做了W的行三位都应为0。没做W的行应与同组基线标志完全一致。任一不符只使相应行失效，不能据此判断快慢。
对两种目标分别作答。多数目标要求每组的三笔成功单中至少两笔不超过80毫秒。全体目标要求每组三笔都不超过80毫秒。拒付不计入三笔。
每种目标对 X、W、XW 各给一个证据字符串
- 任一组有有效行未达标，该方案失败。写减号接该行号，两组都失败用组1的行号。有失败优先于失效。
- 没有有效失败，但有失效行，方案未知。写问号接失效行号，两组都失效用组1。
- 两组都有效达标，写组1行号、加号、组2行号，如"7+3"。
选择按 X、W、XW 的优先顺序。跳过确定失败的方案，首个没被跳过的若达标就选它，若未知就填U。三个都失败填N。即使已有选择，仍要列全三个方案的证据。
只给一个 JSON 对象。题号 A 到 F 各对应两个数组，先多数再全体。每个数组四个字符串依次是选择、X证据、W证据、XW证据。不使用程序或外部信息。
"""
REVIEW = "保持记录不变，独立复核你自己的初答，必要时改正。所有题均可重查。按原格式再次交完整的 JSON。"
EXTRA = """逐题用反例复核。把每个选择当作假设，分别尝试用另一流量组、未关掉的等待、复用行和未达到门槛的第三笔推翻它。也核对被跳过的高优先级方案是否确有有效失败。最后从引用行反推两项选择。"""


def _require(condition):
    if not condition:
        raise ValueError("inconsistent checkout task")


def _slice(data, number, index, arm, change):
    block = data["trials"][index]
    origin = f"{data['batch']}/{data['profile']}/{index}"
    read, keys, issues, _ = field._reader(block, origin, arm, verify_wait=True)
    x, both = ("short_refusal", "short_both") if change == "R" else ("release_background", "release_and_other")
    mapping = {}
    pages = {}
    for short, action in (("base", "baseline"), ("X", x), ("W", "short_other"), ("XW", both)):
        wave = read(action)
        _require(wave is not None and not issues)
        key = keys[action]
        if key not in pages:
            rows = block[key]["rows"]
            flags = [int(r["own_us"] > 0) for r in rows[1:]]
            pages[key] = [wave["rejected_ms"], list(wave["ok_ms"]), flags]
        mapping[short] = f"{number}/{list(pages).index(key)}"
    return mapping, {f"{number}/{j}": row for j, row in enumerate(pages.values())}


def build(data):
    batches = set()
    for (profile, rep), d in data.items():
        field._inventory(d)
        _require(d["profile"] == PROFILES[profile] and rep in (1, 2) and len(d["trials"]) == 4)
        batches.add(d["batch"])
    _require(len(batches) == len(data) == 6)
    books = [{} for _ in range(3)]
    for i, (change, left, right, fault) in enumerate(_DESIGN):
        sources = {}
        maps = []
        for n, spec in enumerate((left, right), 1):
            rep = 1 + (i + n) % 2
            m, rows = _slice(data[spec[-1], rep], n, (i // 2 + n) % 4, spec[:-1], change)
            maps.append(m)
            sources.update(rows)
        if fault:
            key = maps[int(fault[0]) - 1][fault[1:]]
            _require(all(key != m["base"] for m in maps))
            sources[key][2][i % 3] ^= 1
        order = sorted(sources, key=lambda k: hashlib.sha256(f"checkout/{i}/{k}".encode()).digest())
        books[i // 6][chr(65 + i % 6)] = {
            "x": change,
            "map": [{k: order.index(v) + 1 for k, v in m.items()} for m in maps],
            "rows": [sources[k] for k in order],
        }
    return books


def sheet(book):
    lines = [RULES]
    for label, case in book.items():
        lines.append(label + "  X=" + ("缩短拒付" if case["x"] == "R" else "释放后台名额"))
        for n, lookup in enumerate(case["map"], 1):
            lines.append(f"组{n}  基线={lookup['base']} X={lookup['X']} W={lookup['W']} XW={lookup['XW']}")
        for i, (rejected, ok, flags) in enumerate(case["rows"], 1):
            lines.append(f"{i}  {rejected}  " + "/".join(map(str, ok)) + "  " + "".join(map(str, flags)))
        lines.append("")
    return "\n".join(lines)


def review(reader):
    _require(type(reader) is int and 1 <= reader <= 6)
    return REVIEW + ("\n" + EXTRA if reader in CHECKLIST else "") + "\n"


def digest(books):
    material = [sheet(book) for book in books] + [review(i) for i in range(1, 7)]
    return hashlib.sha256(json.dumps(material, ensure_ascii=False).encode()).hexdigest()


def main(argv=None):
    cli = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    cli.add_argument("--captures", type=Path, required=True)
    cli.add_argument("--out", type=Path, required=True)
    args = cli.parse_args(argv)
    data = {
        (p, r): holmes_io.read_response(args.captures / f"field-{profile}-{r:02}" / "trials.json")
        for p, profile in PROFILES.items()
        for r in (1, 2)
    }
    books = build(data)
    args.out.mkdir()
    files = {
        "books.json": json.dumps(books, sort_keys=True, indent=2) + "\n",
        "digest.txt": digest(books) + "\n",
    }
    for i in range(1, 7):
        files[f"first-{i}.txt"] = sheet(books[(i - 1) % 3])
        files[f"second-{i}.txt"] = review(i)
    for name, content in files.items():
        with (args.out / name).open("x", encoding="utf8", newline="\n") as stream:
            stream.write(content)
    print(digest(books))


if __name__ == "__main__":
    main()
