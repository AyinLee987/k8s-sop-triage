import json

from scripts import upstream_scan as s


def test_prose_excludes_quotes_commands_and_fences():
    text = """
> frontend
kubectl logs paymentservice
~~~ sh
checkoutservice
~~~
“currencyservice” 「推荐服务」 `productcatalogservice`
最后看购物车和广告服务、Redis。
"""
    assert s.mentions(s.prose(text)) == (
        set(),
        {"cartservice", "adservice", "redis-cart"},
    )
    assert s.mentions("查 cartservice-01 的购物车") == ({"cartservice"}, set())


def test_tool_result_users_and_final_answer_are_not_public_intermediate_claims():
    todo = {
        "function": {
            "name": "TodoWrite",
            "arguments": json.dumps({"todos": [{"content": "inspect cartservice"}]}),
        }
    }
    log = {
        "function": {
            "name": "fetch_pod_logs",
            "arguments": json.dumps(
                {"pod_name": "shippingservice-h5klm-9p456", "namespace": "boutique"}
            ),
        }
    }
    items = [
        {"role": "user", "content": "adservice"},
        {
            "role": "assistant",
            "content": "先查前端和 emailservice",
            "tool_calls": [todo, todo],
        },
        {"role": "tool", "content": "adservice"},
        {"role": "assistant", "content": "", "tool_calls": [log]},
        {"role": "assistant", "content": "recommendationservice"},
    ]
    assert s.scan(items) == {
        "last": 3,
        "spoken": [1],
        "todos": [1],
        "channels": {
            "log": {"shippingservice": [2]},
            "body": {"emailservice": [1]},
            "alias": {"frontend": [1]},
            "todo": {"cartservice": [1]},
        },
    }


def test_published_counts_use_real_trajectory_shape():
    records = s.verified()
    assert len(records) == 42
    assert sum(v["last"] - 1 for v in records.values()) == 784
