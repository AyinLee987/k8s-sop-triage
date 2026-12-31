"""Publish one row for each actual ticket and pass, including every hold."""

import csv
from io import StringIO

from scripts import held_choice_result as result

DOC = result.DOC.with_name("HELD_CHOICE.csv")


def render(data):
    buf = StringIO(newline="")
    writer = csv.writer(buf, lineterminator="\n")
    header = [
        "ticket",
        "pass",
        "target",
        "top_operation_target",
        "old_T_hold",
        "old_M_hold",
    ]
    for arm in "TMN":
        header.extend([arm + "_suggested", arm + "_action", arm + "_outcome"])
    writer.writerow([*header, "all_valid", "strong", "weak", "replicated"])
    verdict = data["decision"]
    trials = zip(data["answers"], verdict["passes"], strict=True)
    for i, (answers, measure) in enumerate(trials, 1):
        for ticket, row in sorted(data["rows"].items()):
            values = [ticket, i, row["target"], row["interface"], row["T"], row["M"]]
            for arm in "TMN":
                answer = answers[ticket][arm] or {}
                outcome = measure["cases"][ticket][arm]["outcome"]
                values.extend(
                    [answer.get("service", ""), answer.get("dispatch", ""), outcome]
                )
            flags = [
                ticket not in measure["incomplete"],
                ticket in measure["strong"],
                ticket in measure["weak"],
            ]
            flags.append(
                ticket in verdict["repeated"] if len(data["answers"]) == 2 else ""
            )
            writer.writerow([*values, *flags])
    return buf.getvalue()


if __name__ == "__main__":
    DOC.write_text(render(result.verified()), encoding="utf8", newline="\n")
