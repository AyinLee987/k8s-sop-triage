"""R365. Verify the two sealed stages, then recompute all five strategies offline."""

from scripts import history_revision_score as grades
from scripts import skip_live_input as source
from scripts import skip_live_score as accounting

h, need, s = source.h, source.need, source.sessions
DOC = source.DOC.with_name("SKIP_LIVE.json")
REVIEWS = "3048e45ca309859eed96a533aa521db6ca937422796e3f4d3b4c3cd9cded51a2"
DIGEST = "f5f248018d146de4a5e18ab418df23ff30ce88415a9da80af55140aef25fe7e6"


def calculate(lock, data):
    need(h.digest(lock) == source.DIGEST)
    source.validate(lock)
    plan = {k: v for k, v in data.items() if k != "grades"}
    need(h.digest(plan) == REVIEWS)
    for j, record in data["grades"].items():
        grades.judge(plan["jobs"][j][0], record["marks"])
    return accounting.score(lock, data)


def readback(root):
    lock = source.verified()
    data = s.execute(root, lock, expected=REVIEWS)
    return {"input": source.DIGEST, "data": data, "results": calculate(lock, data)}


def verified():
    record = h.get(DOC)
    need(h.digest(record) == DIGEST)
    need(record["input"] == source.DIGEST)
    need(record["results"] == calculate(source.verified(), record["data"]))
    return record["results"]


if __name__ == "__main__":
    score = verified()
    for name, arm in score["groups"].items():
        print(name, arm["stable"], arm["total"])
    print(score["cost"])
    print(score["checks"], score["advance"])
