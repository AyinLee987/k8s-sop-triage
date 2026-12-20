"""The selected Pods may be returned in either order, with the same logical result."""

import product_inspect_loopback as lab
import pytest
from test_product_page import SESSION

from triage.product_inspect import normalize
from triage.product_review import review


@pytest.mark.parametrize("reverse", [False, True])
@pytest.mark.parametrize("case", ["list", "detail", "masked", "other_pod", "split"])
def test_log_order_changes_only_the_local_citation(case, reverse):
    trial = lab.Trial(case, session=SESSION)
    stream = bytearray()
    for pod in lab.PODS[::-1] if reverse else lab.PODS:
        code, _, body = trial.request(
            f"{lab.API}/{pod}/log",
            {"container": ["server"], "sinceSeconds": ["60"]},
            "",
        )
        assert code == 200
        for line in body.splitlines(keepends=True):
            stream.extend(f"[pod/{pod}/server] ".encode() + line)
    result = review(
        http_status=200, body=trial.body(), logs=normalize(bytes(stream)), session=SESSION, expected_cards=4
    )
    assert result.stage == lab.EXPECTED[case]
    assert result.visible_cards == 0 and result.status == "violation"
    if case in ("split", "other_pod"):
        assert result.warning_line is result.rpc_code is None
    else:
        assert result.warning_line == (8 if reverse else 4)
