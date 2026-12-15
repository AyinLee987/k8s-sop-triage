from experiments.log_sample import complement as second
from experiments.log_sample import policy


def test_change_only_after_a_short_slow_result_and_never_consult_actual_membership():
    first = policy.Page(100, 200, 0, 0)
    for lag in (0, 15):
        ctx = policy.Context(90, lag, 11)
        for prefix in [(), (first,), (first, policy.Page(11, 11, 9, 2)), (first, policy.Page(4, 9, 3, 1))]:
            assert second.choose("complement", ctx, prefix) == policy.choose("adaptive", ctx, prefix)
        missing = (first, policy.Page(8, 8, 8, 0))
        assert second.choose("complement", ctx, missing) == policy.Query("checkout", 0, 90)
        assert not second.choose("complement", ctx, (*missing, first))
        assert not second.choose("complement", ctx, (*missing, first, first))
        for arm in policy.POLICIES:
            assert second.choose(arm, ctx, missing) == policy.choose(arm, ctx, missing)


def test_separate_replicate_seed_and_no_pooled_reporting():
    assert second.DEVELOPMENT[0] != second.REPLICATION[0]
    assert second.ARMS == (*policy.POLICIES, "complement")
