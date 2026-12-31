"""R396. Score the sealed action choices on fresh, independently executed replays."""

from pathlib import Path

from scripts import cue_timing_result as previous
from scripts import cue_withdrawal_effect as attribution
from scripts import cue_withdrawal_replay as fresh
from scripts import cue_withdrawal_score as policy

t, h, need = fresh.t, fresh.h, fresh.need
DOC = t.DOC.with_name("CUE_WITHDRAWAL_RESULT.json")
DIGEST = "e57d7e046f9dde08a9c226114268e675b7b7cb8ec4d3858ee028521dbab19b4a"


def payload():
    actions, cost = fresh.audit.verified()
    replay, usage = fresh.verified()
    previous.verified()
    originals, _ = previous.payload()
    old = {
        k: {slot: group[slot] for slot in ("C1", "C2")}
        for k, group in originals["answers"].items()
    }
    return {
        "pages": originals["pages"],
        "labels": originals["labels"],
        "old": old,
        "actions": actions,
        "replay": replay,
    }, {"audit": cost, "replay": usage}


def collect():
    data, cost = payload()
    return {
        "sources": [t.DIGEST, fresh.audit.DIGEST, fresh.DIGEST, previous.DIGEST],
        "usage": cost,
        "score": policy.score(**data),
        "effects": attribution.effects(**data),
    }


def verified():
    d = h.get(DOC)
    need(h.digest(d) == DIGEST and d == collect())
    return d


def render():
    template = (
        Path(__file__).with_name("cue_withdrawal_view.html").read_text(encoding="utf8")
    )
    data, _ = payload()
    for key in ("old", "replay"):
        for group in data[key].values():
            for mark in group.values():
                if mark:
                    del mark["sha"]
    text = h.encode(data)
    need(template.count("__DATA__") == 1 and "<" not in text)
    return template.replace("__DATA__", text)


if __name__ == "__main__":
    print(verified()["usage"])
    t.DOC.with_suffix(".html").write_text(render(), encoding="utf8", newline="\n")
