"""No images or cluster needed to check the loopback experiment's boundaries."""

import pytest

from experiments.business import cart_probe_pod as spec
from experiments.business.cart_probe_worker import observations


def test_only_private_cache_address_changed():
    namespace, basket = spec.render("sop-probes-0123456789ab")
    assert basket["metadata"]["namespace"] == namespace["metadata"]["name"]
    pod = basket["spec"]
    assert not any(
        pod.get(k)
        for k in (
            "hostPID",
            "hostNetwork",
            "hostIPC",
            "automountServiceAccountToken",
            "enableServiceLinks",
        )
    )
    assert 380 <= pod["activeDeadlineSeconds"] <= 600
    assert pod["restartPolicy"] == "Never"
    assert pod["volumes"] == [{"name": "redis-data", "emptyDir": {}}]
    c = {item["name"]: item for item in pod["containers"]}
    for item in c.values():
        assert item["securityContext"]["capabilities"] == {"drop": ["ALL"]}
        assert not item["securityContext"]["allowPrivilegeEscalation"]
        assert item["imagePullPolicy"] == "Never"
    assert c["server"]["livenessProbe"]["grpc"]["port"] == 7070
    assert c["redis"]["livenessProbe"]["tcpSocket"]["port"] == 6379
    assert c["server"]["env"] == [{"name": "REDIS_ADDR", "value": "127.0.0.1:16379"}]
    assert c["reader"]["command"][:4] == ["python", "-B", "-u", "-c"]
    assert "$(" not in c["reader"]["command"][4]


@pytest.mark.parametrize(
    "bad",
    [
        "default",
        "boutique",
        "kube-system",
        "sop-probes-aa",
        "sop-probes-000000000000/bad",
    ],
)
def test_refuses_other_namespace(bad):
    with pytest.raises(ValueError):
        spec.render(bad)


REQUEST = b"*5\r\n$5\r\nHMGET\r\n$4\r\nuser\r\n"
EMPTY = b"*3\r\n$-1\r\n$-1\r\n$-1\r\n"


def test_requires_corresponding_key_and_empty_response_on_one_link():
    data = [
        (1, "out", REQUEST[:9], 0),
        (1, "out", REQUEST[9:], 0),
        (1, "back", EMPTY, 180),
        (2, "back", b"+PONG\r\n", 1),
    ]
    assert observations(data, "user") == (1, 1, 1, 180, 2)
    assert observations(data, "other")[0] == 0
    assert observations([*data[:2], (2, "back", EMPTY, 180)], "user")[0] == 0
    assert observations([*data[:2], (1, "back", b"+PONG\r\n", 180)], "user")[0] == 0
    assert (
        observations(data + [(3, "out", REQUEST, 0), (3, "back", EMPTY, 182)], "user")[
            0
        ]
        == 0
    )
