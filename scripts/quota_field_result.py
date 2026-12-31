"""R434. Verify the sealed replay against the historical CPU component grade."""

from collections import Counter

from scripts import quota_field_score as score
from scripts import quota_fields as t
from scripts import quota_signal_score as previous

h, need = t.h, t.need
DOC = t.DOC.with_name("QUOTA_FIELD_RESULT.json")
DIGEST = "e787eaba36fdce4755b5af0481909c5b7efccee82cbb5b4873e05aa4839b4eeb"


def collect():
    cases = t.verified()["cases"]
    truth = previous.verified()["truth"]
    results = score.evaluate(cases, truth)
    end = {}
    for arm in "ABC":
        counts = Counter()
        for row in cases.values():
            counts.update(row["wide"][arm]["end_states"])
        end[arm] = dict(sorted(counts.items()))
    return {"inputs": [t.DIGEST, previous.DIGEST], "final_pairs": end, "score": results}


def verified():
    data = h.get(DOC)
    need(h.digest(data) == DIGEST == h.digest(collect()))
    return data


if __name__ == "__main__":
    data = verified()
    print(h.encode(data["final_pairs"]))
    for mode, reading in data["score"].items():
        print(mode, h.encode(reading["groups"]["all"]))
