"""R400. Join service labels only to frozen, two-step observed choices."""

from scripts import commitment_result as past
from scripts import reversal_archive as t
from scripts import reversal_score

h, need = t.h, t.need
DOC = t.DOC.with_name("REVERSAL_RESULT.json")
DIGEST = "06dc9976b07feab67591c298ea7592eb07985228e5dd274ed70f8aec6533c137"


def collect():
    data = t.verified()
    past.verified()
    targets = past.references()
    need(len(targets) == 132)
    return {
        "sources": [t.DIGEST, past.DIGEST],
        "targets": targets,
        "comparison": reversal_score.score(data, targets),
    }


def verified():
    data = h.get(DOC)
    need(h.digest(data) == DIGEST and data == collect())
    return data


if __name__ == "__main__":
    from scripts import reversal_check

    archive = verified()
    reversal_check.check(t.verified(), archive["targets"], archive["comparison"])
    print(archive["comparison"]["totals"])
