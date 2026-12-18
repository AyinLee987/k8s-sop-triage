"""Loss before display and eviction at the last-N cut are different failures."""

from scripts import drift_clock_authors as authors
from scripts import drift_clock_pressure as pressure
from triage import log_window_preflight


def test_one_extra_new_line_can_evict_the_earliest_required_line():
    task = authors.TASKS[0][0]
    batch = authors.revise(authors.fixture("drafts")[0], authors.fixture("preview_review")[0])

    def trial(n):
        return pressure.observe(task, batch[0], log_window_preflight.UPSTREAM, n)

    assert trial(45)["target"] == [0, 1, 2, 3, 4]
    assert trial(46) == {"target": [1, 2, 3, 4], "outside": 46, "evicted": [0], "missed_by_clock": []}
    assert trial(50)["target"] == [] and trial(50)["evicted"] == [0, 1, 2, 3, 4]


def test_intervention_can_do_worse_than_the_unmodified_draft_at_the_same_cap():
    counts = pressure.collect()["counts"]
    for k, group in counts.items():
        assert group["draft"]["clock"] == 21 and group["draft"]["evicted"] == 0
        assert group["fixed"]["target"] == 60 and not group["fixed"]["outside"]
        preview = group["preview"]
        assert not preview["clock"] and preview["outside"] == 6 * int(k)
        assert preview["evicted"] == max(int(k) - 45, 0) * 6
        assert preview["target"] + preview["evicted"] == 60
    assert counts["50"]["preview"]["only_outside"] == 6
    assert counts["50"]["preview"]["target"] < counts["50"]["draft"]["target"]
