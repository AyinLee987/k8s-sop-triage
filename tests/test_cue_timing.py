import json
from collections import Counter

from scripts import cue_timing as t


def test_inputs():
    d = t.verified()
    jobs = list(d["jobs"].values())
    assert len(jobs) == 80 and len({tuple(j) for j in jobs}) == 80
    for n in range(4):
        assert Counter(a[0] for k, a in jobs[n:48:4]) == dict.fromkeys("ABCD", 3)
    assert jobs[48:] == [
        [k, a[0] + "2"]
        for k, a in reversed(jobs[:48])
        if a[0] in "CD" or d["pages"][k]["conflict"]
    ]
    assert sum(r["conflict"] for r in d["pages"].values()) == 4


def test_fields():
    for info in t.facts().values():
        text = [t.prompt({"观察": []}, info, a).rsplit("\n", 1) for a in "ABCD"]
        assert len({p[0] for p in text}) == 1
        a, b, c, d = [json.loads(p[1])["补充"] for p in text]
        assert set(a.values()) == {None}
        assert c == dict(b, 启动服务=info["cue"])
        assert d == dict(c, 秒差=info["offset"])
        assert -120 <= d["秒差"] < 30
