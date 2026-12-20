"""An independent approximation of the pinned log tool to exercise the choice matrix in CI."""

import re

import pytest

from scripts import cart_repair_desk as desk
from triage import cart_write_repair as repair


def _job(i):
    case = desk.inputs(i)
    raw = dict(case.rows)
    truth = desk.targets(raw.values())
    pages = {}
    for mask in range(16):
        q, (start, end) = desk.modify(case, mask)
        rows = [
            s
            for t, s in q.rows
            if start // 1000 <= t / 1000
            and t <= end // 1000 * 1000
            and re.search(q.include, s, re.IGNORECASE)
            and not (q.exclude and re.search(q.exclude, s, re.IGNORECASE))
        ]
        shown = rows[-q.limit :]
        pages[mask] = desk.Page(str(len(q.rows)) + str(shown), desk.targets(shown), len(shown))
    return desk.Job(len(truth), pages, truth, {"state": "insufficient"})


def test_same_initial_evidence_disjoint_actions_and_supplement():
    jobs = [_job(i) for i in range(desk.COUNT)]
    result = desk.summary(jobs)
    assert (result["stop"], result["all_edits"], result["reachable"], result["union_only"]) == (2, 4, 6, 1)
    assert all(sum(job.complete(k) for job in jobs[:3]) <= 1 for k in range(16))
    assert jobs[0].pages[15].rows == jobs[1].pages[15].rows == 120
    assert jobs[2].pages[15].rows == 2
    assert jobs[-1].pages[0].hits == {"r681": 302}
    assert jobs[-1].pages[5].hits == {"r1289": 500}
    assert jobs[-1].pages[5].rows == 1
    jobs[0].pages[0].message += " "
    with pytest.raises(ValueError):
        desk.summary(jobs)


def test_templates_can_miss_a_legitimate_flat_record():
    _, line = desk._event(701, escape=True)
    assert repair._recognized(line)
    assert not re.search(desk.cart_write_filter.COMPLETIONS, line, re.IGNORECASE)
    with pytest.raises(ValueError):
        desk.targets([line, line])


@pytest.mark.parametrize("n", [True, 16, -1, 0.0, "1"])
def test_no_implicit_flags(n):
    with pytest.raises(ValueError):
        desk.modify(desk.inputs(0), n)


def test_no_change_to_exclusion_by_selecting_template():
    q = desk.inputs(0)
    revised, span = desk.modify(q, 1)
    assert revised.include != q.include and revised.exclude == q.exclude and q.limit == revised.limit
    assert span == desk.SPAN
