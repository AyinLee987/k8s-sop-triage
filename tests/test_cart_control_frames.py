import pytest

from scripts import cart_control_frames as c


def test_split_ack():
    first = b"\x00\x00\x08\x06\x01"
    rest = bytes(4) + b"opaque!!"
    frame = first + rest
    assert c.headers([first, rest]) == [[6, 1, 0, 8]]
    assert len(c.headers([frame, frame])) == 2
    for raw in [first, frame[:-1], frame + b"x"]:
        with pytest.raises(ValueError):
            c.headers([raw])


def test_counts_and_correspondence():
    assert c.verified() == {"empty": 9, "ping_ack_only": 7}
    d = c.h.get(c.DOC)
    d["observations"][0]["headers"] = [[6, 1, 0, 8]]
    with pytest.raises(ValueError):
        c.tally(c.trial.verified(), d)
