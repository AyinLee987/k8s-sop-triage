"""Verify the nested buckets on the same page, including gaps and label checks."""

import pytest

from scripts import checkout_receiver_probe as obs

IDENTITY = {
    "pod": "checkout-a",
    "uid": "one",
    "namespace": "sample",
    "container": "server",
}
LABELS = 'namespace="sample",pod="checkout-a",probe_type="Liveness",container="server"'
PREFIX = obs.projection.PREFIX


def bucket(n):
    return f'{PREFIX}bucket{{le="0.025",{LABELS}}} {n}'


def page(fast=4, mid=2, slow=1):
    n = fast + mid + slow
    return "\n".join(
        [
            "process_start_time_seconds 1700000000",
            f'prober_probe_total{{{LABELS},pod_uid="one",result="successful"}} {n}',
            bucket(fast),
            f'{PREFIX}bucket{{le="0.1",{LABELS}}} {fast + mid}',
            f'{PREFIX}bucket{{le="+Inf",{LABELS}}} {n}',
            f"{PREFIX}count{{{LABELS}}} {n}",
            f"{PREFIX}sum{{{LABELS}}} {fast * 0.01 + mid * 0.06 + slow * 0.20}",
        ]
    )


def point(*a):
    return obs.read(page(*a), **IDENTITY)


def test_interval_is_independent_of_unrelated_pods_and_labels():
    first = point()
    other = bucket(15).replace("checkout-a", "checkout-b")
    last = obs.read(page(4, 9, 1) + "\n" + other, **IDENTITY)
    result = obs.compare(first, last)
    assert result["le25"] == 0 and result["le"] == result["count"] == 7
    assert result["slow"] == 0 and result["decision"] == "fast"
    assert first["le25"] == last["le25"] == 4


@pytest.mark.parametrize(
    "changed",
    [
        "",
        bucket(4) + "\n" + bucket(4),
        bucket(7),
        bucket("3.5"),
        bucket(4).replace("0.025", "0.0250"),
        bucket(4).replace("sample", "elsewhere"),
    ],
)
def test_ambiguous_or_impossible_counter(changed):
    with pytest.raises(ValueError):
        obs.read(page().replace(bucket(4), changed), **IDENTITY)


def test_disjoint_interval_buckets_cannot_decrease_even_during_gap():
    before = point(4, 4, 3)
    after = point(10, 1, 4)
    with pytest.raises(ValueError):
        obs.compare(before, after)
    with pytest.raises(ValueError):
        obs.compare(after, point(12, 4, 6), previous=before)


def test_duration_must_cover_lower_bound_of_all_bucket_groups():
    current = point(1, 9, 0)
    current["total"] = 0.02
    with pytest.raises(ValueError):
        obs.validate(current)


@pytest.mark.parametrize("name", ["R", "E", "P", "X", "Q", "B", "A1", "D", "", None])
def test_other_replicas_are_out_of_scope(name):
    with pytest.raises(ValueError):
        obs.destination("", None, [], None, name)


def test_duration_ceiling_for_snapshot_and_increments():
    with pytest.raises(ValueError):
        obs.validate(dict(point(7, 0, 0), total=0.455))
    start = point(0, 0, 1)
    end = dict(point(7, 0, 1), total=start["total"] + 0.455)
    obs.validate(end)  # The cumulative observation still has an unbounded tail.
    with pytest.raises(ValueError):
        obs.compare(start, end)
    with pytest.raises(ValueError):
        obs.compare(
            end, dict(point(14, 0, 1), total=end["total"] + 0.07), previous=start
        )
