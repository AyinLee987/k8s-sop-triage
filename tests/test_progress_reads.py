import pytest

from scripts import progress_reads as study


def mark(kind="network", stance="assert", span=(2, 7), name="cartservice"):
    return [name, kind, stance, *span]


def test_overlap_required_with_identical_direction():
    point = study.decode_pair([mark()], [mark(span=(5, 9))], 10)
    assert point["agreed"] == [mark(span=(5, 7))]
    assert not point["disputed"] and not point["labels_differ"]
    assert not study.decode_pair([mark()], [mark(span=(7, 10))], 10)["agreed"]


@pytest.mark.parametrize(
    "other",
    [
        [],
        [mark("app")],
        [mark(stance="possible")],
        [mark(stance="exclude")],
        [mark(), mark(stance="exclude")],
        [mark(name="emailservice")],
    ],
)
def test_no_agreement_when_one_reader_or_one_scope_differs(other):
    point = study.decode_pair([mark()], other, 10)
    assert point["disputed"] and not point["agreed"]


def test_unknown_and_observation_do_not_count_as_commitment():
    labels = [mark("unknown"), mark(stance="observation"), mark(name="unknown")]
    point = study.decode_pair(labels, labels, 10)
    assert not point["missing"] and not point["disputed"] and not point["agreed"]


def test_valid_empty_is_different_from_missing():
    assert study.decode_pair([], None, 3)["missing"]
    assert not study.decode_pair([], [], 3)["missing"]
    with pytest.raises(ValueError):
        study.decode_pair([mark()], [], 3)
