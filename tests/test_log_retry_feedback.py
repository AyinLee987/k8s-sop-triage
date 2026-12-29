import pytest

from triage import log_retry_feedback as t

POD = "api-v1-58fjk"
CMD = ["logs", POD]
ERR = b'error: error from server (NotFound): pods "api-v1-58fjk" not found in namespace "boutique"\r\n'


def test_one_actual_error_varies_in_feedback_only():
    for words in [CMD, CMD + ["server"]]:
        assert t.missing(words, 1, ERR)
    assert t.feedback("A", True) == t.ORIGINAL
    assert t.feedback("B", True) == t.MISSING
    assert t.feedback("C", True) == t.MISSING + t.ADVICE
    assert max(len(t.feedback(arm, True)) for arm in "ABC") <= 180
    assert all(t.feedback(s, False) == t.ORIGINAL for s in "ABC")
    assert str(t.QueryFailure(True)) == t.ORIGINAL
    with pytest.raises(ValueError):
        t.feedback("A", 1)


@pytest.mark.parametrize(
    ("cmd", "code", "err"),
    [
        (CMD, 0, b""),
        (CMD, True, ERR),
        (CMD, 2, ERR),
        (["pods", POD], 1, ERR),
        (["logs", POD + "1"], 1, ERR),
        (["logs", POD, "--tail"], 1, ERR),
        (CMD, 1, ERR.replace(b"boutique", b"default")),
        (CMD, 1, ERR.replace(b"pods", b"deployments")),
        (CMD, 1, ERR + b"another error"),
        (CMD, 1, b"error: container missing in pod"),
        (CMD, 1, b"timeout"),
        (CMD, 1, b"BadRequest: container not found"),
        (CMD, 1, b""),
        (CMD, 1, ERR.replace(b"(NotFound)", b"(Forbidden)")),
    ],
)
def test_ambiguous_and_nonpod_failures_cannot_trigger(cmd, code, err):
    assert not t.missing(cmd, code, err)


def miss(n, pod=1, scoped=False):
    return {"n": n, "state": "missing", "pod": pod, "container": scoped}


def test_retries_are_per_object_and_keep_both_first_and_last_positions():
    rows = [
        miss(1),
        miss(2, 2),
        {"n": 3, "state": "other", "pod": 1},
        miss(4, 1, True),
        miss(5, 1, True),
        miss(6, 2),
    ]
    assert t.count_retries(rows) == {
        "missing": [1, 2, 4, 5, 6],
        "repeat": [[1, 1, 4, True], [1, 4, 5, False], [2, 2, 6, False]],
        "recovered": [],
    }


def test_missing_then_present_breaks_the_chain_even_if_name_reused():
    rows = [
        miss(1),
        {"n": 2, "state": "ok", "confirmed": [1]},
        miss(3),
        {"n": 4, "state": "ok", "pod": 1},
        miss(5),
    ]
    assert t.count_retries(rows) == {
        "missing": [1, 3, 5],
        "repeat": [],
        "recovered": [[3, 4]],
    }
    rows[1]["state"] = "other"
    with pytest.raises(ValueError):
        t.count_retries(rows)


def test_other_instance_is_not_a_confirmation():
    rows = [miss(1), {"n": 2, "state": "ok", "confirmed": [2]}, miss(3)]
    assert t.count_retries(rows)["repeat"] == [[1, 1, 3, False]]
    with pytest.raises(ValueError):
        t.count_retries(rows[1:])
