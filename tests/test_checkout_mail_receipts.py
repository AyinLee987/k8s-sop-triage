"""No actual mail or Kubernetes calls."""

import pytest

from scripts import checkout_mail_receipts as m


def page(n):
    return (
        m.MODE
        + "\n"
        + "\n".join(
            m.MESSAGE + m.client.user(i, k) + "@example.invalid has been received."
            for i in range(n + 1)
            for k in range(26 if i else 2)
        )
    )


def test_only_ordered_simulation_receipts():
    assert m.verify(m.MODE) == {"dummy": True, "received": 0}
    for i in range(6):
        assert m.verify(page(i), i) == {"dummy": True, "received": 2 + 26 * i}
    for raw in [
        page(0),
        page(2),
        page(1).replace("dummy", "server"),
        page(1).replace("01-01", "01-02"),
        page(1) + m.MESSAGE,
        page(1).replace("example.invalid", "another.invalid"),
    ]:
        with pytest.raises(ValueError):
            m.verify(raw, 1)


def test_email_only_and_independent_verification(monkeypatch):
    inputs = []

    def check(*args):
        inputs.append(args)
        return "verified"

    monkeypatch.setattr(m.replica, "_verify_pod", check)
    pod = {"spec": {"containers": [{"image": m.IMAGE}]}}
    assert m.destination("n", pod, [pod], "u", "E") == "verified"
    with pytest.raises(ValueError):
        m.destination("n", pod, [pod], "u", "L")
    pod["spec"]["containers"][0]["image"] = "changed"
    with pytest.raises(ValueError):
        m.destination("n", pod, [pod], "u", "E")
    assert len(inputs) == 1 and inputs[0][-1] == "E"
