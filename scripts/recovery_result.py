"""R341. Report performance of frozen step checks against transparent controls."""

from scripts import recovery_steps as assess
from scripts import veto_result as previous
from scripts import witness_result as witness

h, need = witness.h, witness.need
DOC = witness.DOC.with_name("RECOVERY_RESULTS.json")
DIGEST = "e984b00bbbf512ccfa7d5020dae2f416e2272f4e47c730b0cf4b770f48f2ea9e"


def infrastructure():
    rows = previous.archive.verified()["rows"]
    truth = previous.archive.truth()
    picks = previous.picks.verified()
    need(rows.keys() == truth.keys() == picks.keys() and len(rows) == 90)
    groups = {}
    for arm in previous.PRIOR_ARMS:
        cases = {
            k: {
                "target": truth[k]["service"],
                "first": row["first"]["service"],
                "final": row[arm]["service"],
                "emitter": picks[k]["choices"]["emitter"],
                "operation": picks[k]["choices"]["operation"],
            }
            for k, row in sorted(rows.items())
        }
        groups[arm] = assess.evaluate(cases)
    return {"groups": groups, "any": assess.across(groups)}


def code():
    witness.verified()
    answer = witness.read(h.get(witness.DOC)["block"], witness.s.verified())
    rows = witness.cases()
    rules = witness.s.lock.verified()["rules"]
    groups = {}
    for mode in ("T", "M"):
        cases = {
            k: {
                **rows[k + mode],
                "operation": rules[k]["operation"] if mode == "T" else None,
            }
            for k in sorted(rules)
        }
        judges = {
            a: {k: r["wrong"] if (r := answer[k + mode][a]) else None for k in cases}
            for a in witness.s.ARMS
        }
        groups[mode] = assess.evaluate(cases, mode == "M", judges)
    return groups


def build():
    return {
        "prior": previous.archive.DIGEST,
        "picks": previous.picks.DIGEST,
        "review": witness.DIGEST,
        "RE2": infrastructure(),
        "RE3": code(),
    }


def verified():
    d = h.get(DOC)
    need(h.digest(d) == DIGEST and h.encode(d) == h.encode(build()))
    return d


def show(key, group):
    print(key, group["counts"])
    for name, row in group["methods"].items():
        a, b = row["macro"]
        print(
            name,
            row["exact"],
            round(a / b, 3),
            *[
                row[col]
                for col in (
                    "first_wrong",
                    "terminal",
                    "new",
                    "persistent",
                    "changed_wrong",
                    "false_terminal",
                    "recovered_flagged",
                    "recovered_unresolved",
                    "unknown",
                    "missing",
                    "inconsistent",
                )
            ],
        )


if __name__ == "__main__":
    d = verified()
    for k, group in d["RE3"].items():
        show(k, group)
    for k, group in d["RE2"]["groups"].items():
        show(k, group)
    print({k: len(v) for k, v in d["RE2"]["any"]["class"].items()})
