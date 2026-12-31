"""R411. Keep service changes and dispatch harms distinct when comparing repeats."""

from scripts import dispatch_repeat_run as run

h, need, first = run.h, run.need, run.first
DOC = run.DOC.with_name("DISPATCH_REPEAT_RESULT.json")
DIGEST = "2e0330ad4a8a78df6b301d540bca884974d2156bbeb071ccf2f76a7702817e21"


def stable(a, b):
    need(a["ids"] == b["ids"] and a["methods"].keys() == b["methods"].keys())
    out = {}
    for m, u in a["methods"].items():
        v = b["methods"][m]
        need(u["call_ids"] == v["call_ids"])
        x, y = u["vs_b"]["service"], v["vs_b"]["service"]
        out[m] = {
            **{k: sorted(set(x[k]) & set(y[k])) for k in ("gain", "loss")},
            **{
                k: sorted(set(u[k]) & set(v[k]))
                for k in (
                    "right_send_rejected",
                    "wrong_send_caught",
                    "wrong_send_corrected",
                    "wrong_send_missed",
                )
            },
            "unpaired": sorted(set(u["missing"]) | set(v["missing"])),
        }
    return out


def collect():
    one = first.verified()
    two = first.report(first.old.verified()["rows"], *run.verified())
    checks = {}
    for g, a in one["score"].items():
        x, y = one["picks"][g], two["picks"][g]
        checks[g] = {
            "stable": stable(a, two["score"][g]),
            "flip": sorted(k for k in x if x[k] and y[k] and x[k] != y[k]),
        }
    return {"sources": [first.DIGEST, run.DIGEST], "second": two, "compare": checks}


def verified():
    packet = h.get(DOC)
    need(h.digest(packet) == DIGEST and packet == collect())
    return packet


if __name__ == "__main__":
    d = verified()
    first.display(d["second"])
    print(d["compare"])
