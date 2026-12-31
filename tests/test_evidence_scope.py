import pytest

from scripts import evidence_scope as s


@pytest.mark.parametrize(
    ("text", "expect"),
    [
        ("frontend-[ID2]", ["frontend"]),
        ("logs redis-cart-74bc77d689-xp2kl", ["redis-cart"]),
        ("RECOMMENDATIONSERVICE:9001", ["recommendationservice"]),
        ("notfrontend frontend-api emailservice-contract a_frontend", []),
        ("CartService attached to redis-cart", ["cartservice", "redis-cart"]),
    ],
)
def test_name_matching(text, expect):
    assert s.identify(text) == expect


def log(cmd, *body):
    return {
        "号": 7,
        "工具": "logs",
        "状态": "returned",
        "回包": list(body),
        "参数": s.h.encode({"command": "logs " + cmd}),
    }


def test_no_synthetic_join_and_no_cross_warning_if_body_mentions_target():
    a = log("frontend-[ID2]", "cart", "service")
    assert s.inspect(a, "cartservice")["location"] == "none"
    assert s.inspect(a, "frontend")["location"] == "args"
    b = log("frontend-[ID2]", "cartservice:81")
    assert s.inspect(b, "cartservice")["cross"]
    assert s.inspect(b, "cartservice")["location"] == "body"
    assert s.inspect(b, "frontend")["container"] is None


def test_explicit_log_container_only_and_digest_covers_parameters():
    a = s.inspect(log("frontend-[ID2] log-shipper", "msg"), "frontend")
    b = s.inspect(log("frontend-[ID2] server", "msg"), "frontend")
    assert a["sidecar"] and not b["sidecar"] and a["digest"] != b["digest"]
    panel = s.inspect(
        {
            "号": 101,
            "service": "frontend",
            "container": "log-shipper",
            "status": "no_probe",
        },
        "frontend",
    )
    assert panel["named"] and not panel["sidecar"] and panel["status"] == "no_probe"


def test_complete_and_frozen():
    data = s.verified()
    assert len(data) == 110
    assert sum(len(v["picks"] or []) for v in data) == 69
    with pytest.raises(ValueError):
        s.check(data[:-1] + [data[0]])
