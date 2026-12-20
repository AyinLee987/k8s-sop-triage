"""Run-level consistency for the parsed kubectl and legacy server labels."""

import pytest
from test_cart_capture import _case as cart_case
from test_cart_rpc_rejection import _pair
from test_charge_capture import _case as payment_case

from triage import cart_capture, charge_capture


@pytest.fixture(params=["cart", "payment"])
def observer(request):
    if request.param == "cart":
        return cart_capture, cart_case(*_pair())[0]
    return charge_capture, payment_case()


def test_explicit_pod_matches_trusted_reader_without_changing_the_diagnostic(observer):
    capture, case = observer
    expected = capture.measure(*case)
    assert expected
    for row in case[0]:
        row.container = case[1]["pod_name"] + "/server"
    assert capture.measure(*case) == expected


@pytest.mark.parametrize(
    "pattern",
    [
        "{pod}-extra/server",
        "pod/{pod}/server",
        "{pod}/proxy",
        "{pod}/other/server",
        "{pod}/server/",
        "{pod}/SERVER",
        "/server",
        None,
    ],
)
def test_uniform_wrong_source_is_rejected_even_with_a_common_suffix(observer, pattern):
    capture, case = observer
    for row in case[0]:
        row.container = pattern and pattern.format(pod=case[1]["pod_name"])
    with pytest.raises(ValueError):
        capture.measure(*case)


@pytest.mark.parametrize("index", [0, -1])
@pytest.mark.parametrize("short_first", [True, False])
def test_mixed_source_spelling_even_on_a_filtered_or_out_of_window_row(observer, index, short_first):
    capture, case = observer
    full = case[1]["pod_name"] + "/server"
    for row in case[0]:
        row.container = "server" if short_first else full
    case[0][index].container = full if short_first else "server"
    with pytest.raises(ValueError):
        capture.measure(*case)


def test_payment_still_requires_a_successful_empty_previous_read():
    case = payment_case()
    for row in case[0]:
        row.container = case[1]["pod_name"] + "/server"
    case[-1][0] = (True, ("failed", 0, False, 1))
    with pytest.raises(ValueError):
        charge_capture.measure(*case)
