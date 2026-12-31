"""R363. Require the original pattern to recur before running the grid."""

from scripts import second_service as s

h, need = s.h, s.need
DOC = s.DOC.with_name("SECOND_SERVICE_HINT.json")
DIGEST = "6b62137d31623c504ed0c505145ce9b066a0873947c4a8c3696ca8c7c07eb920"


def verify(data):
    need(h.digest(data) == DIGEST and data["plan"] == s.DIGEST)
    item = s.assess(data["block"], "hint", s.verified())
    need(all(data[k] == v for k, v in item.items()))
    need(item["score"]["next"] is None)
    return item


if __name__ == "__main__":
    item = verify(h.get(DOC))
    print(item["refs"])
    print(item["score"]["checks"], item["cost"])
