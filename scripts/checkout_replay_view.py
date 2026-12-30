"""Offline replay of public handoff fields and verified evidence ranges."""

from __future__ import annotations

import argparse
from pathlib import Path

from scripts import checkout_handoff_score as result
from scripts import checkout_query_order as order

trial, h, need = result.trial, result.h, result.need
b = trial.b
TEMPLATE = Path(__file__).with_suffix(".html")
DELIMITER = "<!--REPLAYS-->"


def frames(data, ms=20):
    need(ms == 20)
    fixed = order.check()["20"]["rows"]
    truth = result.contexts()
    cohort = trial.cohort()
    rows = {}
    for batch, d in data["waves"].items():
        for i, (_, initial, selected, outputs) in result.samples(int(batch), d).items():
            need(i not in rows)
            v = cohort[i]
            ref = truth[i][2]
            policy = fixed[i]["relations"]
            record = data["summary"]["table"][str(i)]
            tracks = {}
            for key in trial.CHOICES:
                ranges, _ = b.consult(key, v["P"], v["T"], ms * b.MS, v.__getitem__)
                need(ref[key] == b.states(ranges))
                tracks[key] = {
                    "can": ref[key],
                    "answer": outputs[key],
                    "intervals": ranges,
                    "detail": None if key == "logs" else v[key],
                }
            rows[i] = {
                "index": i + 1,
                "batch": batch,
                "p": v["P"],
                "t": v["T"],
                "prior": initial,
                "plan": selected,
                "paths": tracks,
                "status": record["status"],
                "rescued": bool(record["saves"]),
                "opposite": policy["opposite"],
                "prefer": policy["preserve"],
            }
    return [rows[k] for k in sorted(rows)]


def render(rows):
    need(rows)
    template = TEMPLATE.read_text(encoding="utf8")
    need(template.count(DELIMITER) == 1)
    return template.replace(DELIMITER, h.encode(rows).replace("<", r"\u003c"))


def main():
    cmd = argparse.ArgumentParser(description=__doc__)
    cmd.add_argument("out", type=Path)
    opt = cmd.parse_args()
    need(opt.out.suffix.lower() == ".html")
    page = render(frames(result.check()))
    with opt.out.open("x", encoding="utf8", newline="\n") as stream:
        stream.write(page)


if __name__ == "__main__":
    main()
