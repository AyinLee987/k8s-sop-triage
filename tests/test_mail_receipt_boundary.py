"""R293. The report uses two clocks and a recipient, which do not identify an RPC."""

from collections import Counter

import pytest

from scripts import mail_receipt_boundary as m


def test_receipt_and_confirmation_are_exact_even_at_epoch_scale():
    recv = '{"timestamp":1704067200.1234567,"severity":"info","name":"server","taskName":null,"message":"A request to send order confirmation email to a@test has been received."}'
    sent = r'{"timestamp":"2024-01-01T00:00:00.123806699Z","severity":"info","message":"order confirmation email sent to \"a@test\""}'
    a, x, d = m.parse(recv, "email", "emailservice")
    b, y, e = m.parse(sent, "checkout", "checkoutservice")
    assert (a, b, d, e, y - x) == ("a@test", "a@test", 7, 9, 349999)
    with pytest.raises(ValueError):
        m.parse(recv.replace("null,", 'null,"order":"x",'), "email", "emailservice")
    with pytest.raises(ValueError):
        m.parse(
            recv.replace("received.", "received. Retrying"), "email", "emailservice"
        )
    with pytest.raises(ValueError):
        m.parse(sent.replace("806699Z", "8066999Z"), "checkout", "checkoutservice")


@pytest.mark.parametrize(
    ("value", "hit"), [(-400000, 0), (349999, 0), (350000, 1), (449999, 1), (450000, 0)]
)
def test_signed_half_up(value, hit):
    s = m.stats([value])
    assert s["rounds_to_0_4"] == hit
    assert s["negative"] == (value < 0)
    assert s["median_twice_ns"] == value * 2


def test_singleton_per_recipient_and_reread():
    data = {"sent": {}, "received": {}}
    for call in [5, 2]:
        m.track(
            data["sent"], Counter(), "pod", "same", ("x", 0, 9), [call, 1, call + 1]
        )
    m.track(data["received"], Counter(), "mail", "a", ("x", 400000, 7), [3, 1, 4])
    r = {"groups": m.project(data, False), "turn": 7, "clear_reads": []}
    result = m.summarize(r, False)
    assert result["counts"]["sent_reread"] == 1
    assert result["visible"]["4"]["negative"] == 1
    assert "same" not in m.h.encode(r)
    assert "pod" not in m.h.encode(r)
    # A different sender is not a reread, even if the line matches exactly.
    m.track(data["sent"], Counter(), "other", "same", ("x", 0, 9), [6, 2, 7])
    r["groups"] = m.project(data, False)
    assert m.summarize(r, False)["counts"]["multiple"] == 1
    assert r["groups"][0]["delta_ns"] is None


def test_multiple_occurrences_in_a_page_remain_ambiguous():
    data = {"sent": {}, "received": {}}
    page = Counter()
    for line in (1, 2):
        m.track(data["sent"], page, "pod", "same", ("a", 0, 9), [2, line, 3])
    for name in ("a", "b"):
        m.track(
            data["received"], Counter(), "inbox", name, (name, 0, 8), [3, ord(name), 4]
        )
    r = {"groups": m.project(data, False), "turn": 4, "clear_reads": []}
    result = m.summarize(r, False)
    assert result["all"] == {"n": 0}
    assert result["counts"]["multiple"] == result["counts"]["received_only"] == 1


@pytest.mark.parametrize(
    ("value", "expected"),
    [(-1, "early"), (0, "early"), (1, "gap"), (5, "gap"), (6, "late")],
)
def test_window_boundary(value, expected):
    assert m.band(value) == expected


def test_cannot_mix_days_or_reuse_a_source_position():
    data = {"sent": {}, "received": {}}
    for i, k in enumerate(data):
        m.track(data[k], Counter(), "pod", k, ("a", i * m.DAY * m.NS, 9), [2, 2, 3])
    with pytest.raises(ValueError):
        m.project(data, True)
    r = {"groups": m.project(data, False), "turn": 3, "clear_reads": []}
    with pytest.raises(ValueError):
        m.summarize(r, False)


def test_anonymous_rows():
    data = m.check()
    a, b, c = data["summary"]
    assert [s["all"]["n"] for s in (a, b, c)] == [23, 27, 22]
    assert [s["all"]["rounds_to_0_4"] for s in (a, b, c)] == [16, 18, 15]
    assert c["windows"]["early"] == c["windows"]["gap"] == {"n": 0}
    assert c["claimed_seconds"] == {"sent": [2, 1, 1, 1, 1, 1], "received": [0] * 6}
    assert c["first_receipt_sec"] == 649
    assert c["visible"]["11"]["n"] == 6
    assert c["visible"]["14"]["n"] == 16
    assert c["all"]["median_twice_ns"] == 814358
    assert data["reports"][2]["spans"][2][:2] == [2525, 2609]
    assert "@" not in m.h.encode(data)
