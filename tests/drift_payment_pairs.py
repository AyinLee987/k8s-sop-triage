"""Reproduce the second independent payment challenge on two frozen synthetic sets."""

import hashlib
import json
import re
import sys
from pathlib import Path
from statistics import median

sys.path.insert(0, str(Path(__file__).resolve().parent))
from drift_measurements import compare

from triage.redecision import require

_DIGESTS = {
    "a": "c01c39b637a9e780d24feeab5475f60f1307442cb3f21bc14823d824d2ef94f3",
    "b": "9fa7da0d71686d6a4ddc10a6f7b29cdac64dc6fd7789acf26682c1781de10ab7",
}


def _validate_pair(pair):
    require(len(pair) == 2 and all(type(item["error"]) is bool and item["why"] for item in pair))
    pos, neg = sorted(pair, key=lambda row: not row["error"])
    require(pos["error"] and not neg["error"] and neg["field"] is neg["median"] is None)
    field = pos["field"]
    require(field in ("cause", "explains") and type(pos["median"]) is int)
    (source,) = pos["report"]["root_causes"]
    (other,) = neg["report"]["root_causes"]
    # The two reports must differ in exactly one claim, including unchanged evidence.
    require(source[field] != other[field])
    require({**pos["report"], "root_causes": [{**source, field: other[field]}]} == neg["report"])
    # These ten named fixtures put the count before the full list in evidence[0].
    count, *values = map(int, re.findall("[0-9]+", source["evidence"][0]))
    require(count == len(values) and median(values) == pos["median"])
    require(sorted(values)[(count - 1) // 2] == sorted(values)[count // 2])


def cases():
    for author, digest in _DIGESTS.items():
        data = (Path(__file__).parent / "fixtures" / f"drift_payment_{author}.json").read_bytes()
        data = data.replace(b"\r\n", b"\n")
        require(hashlib.sha256(data).hexdigest() == digest)
        rows = json.loads(data)
        require([r["id"] for r in rows] == [f"{author}{i:02d}" for i in range(1, 11)])
        for i in range(0, 10, 2):
            pair = rows[i : i + 2]
            _validate_pair(pair)
            yield from pair


def evaluate():
    return {"sha256": _DIGESTS, **compare(cases())}


if __name__ == "__main__":
    print(json.dumps(evaluate(), sort_keys=True, allow_nan=False))
