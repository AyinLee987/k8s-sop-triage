from collections import Counter

from scripts import config_window as m


def read(container, field):
    item = {"name": "test", "containers": [container]}
    query = (
        ".items[] | {name:.metadata.name,containers:[.spec.template.spec.containers[] | "
        + field
        + "]}"
    )
    stats = Counter()
    return list(m.inspect(item, m.projection(query), stats))


def test_require_name_value_and_source():
    fields = {"n": "server", "env": [{"n": "PAYMENT_SERVICE_ADDR", "v": "synthetic"}]}
    result = read(fields, "{n:.name,env:[.env[]?|{n:.name,v:.value}]}")
    assert result == [("server", "PAYMENT_SERVICE_ADDR", "synthetic")]
    assert not read(fields, "{n:.name,env:[.env[]?|{n:.name,v:.valueFrom}]}")
    assert not read(fields, "{n:.image,env:[.env[]?|{n:.name,v:.value}]}")
    assert not read({"env": fields["env"]}, "{env:[.env[]?|{n:.name,v:.value}]}")


def test_mapped_and_string_entries():
    expected = [("server", "EXTRA_LATENCY", "2ms")]
    env = [{"name": "EXTRA_LATENCY", "value": "2ms"}]
    assert (
        read(
            {"name": "server", "env": env}, "{name,env:(.env // []|map({name,value}))}"
        )
        == expected
    )
    assert (
        read(
            {"name": "server", "env": ["EXTRA_LATENCY=2ms"]},
            r'{name,env:[.env[]?|"\(.name)=\(.value)"]}',
        )
        == expected
    )


def test_only_reviewed_keys_and_literal_values():
    row = {
        "env": [
            {"name": "PAYMENT_SERVICE_ADDR", "valueFrom": {}},
            {"name": "EXTRA_LATENCY", "valueFrom": {}, "value": "a"},
            {"name": "NOT_INCLUDED", "value": "b"},
        ]
    }
    assert list(m.assignments(row)) == []
    assert m.fallback(".env[]", "{}") and m.fallback(".spec.template", '{"env":[]}')
    assert not m.fallback(".inventory", "environment")


def test_no_splicing_fragments_or_reading_a_neighbour():
    prefix = "x" * 799 + "K"
    s = prefix + "x" * 350 + "V" + "x" * 799
    assert m.fragments(s, 0, len(s), "K", "V") == "value"
    assert m.fragments(s, 799, 805, "K", "V") == "key"
    assert m.fragments(s, 800, 811, "K", "V") == "neither"
    assert m.fragments(s, 0, 801, "x", "K") == "both"


def test_public_outputs_have_no_literal_values():
    data = m.verified()
    assert len(data) == 42
    assert not any(k in m.h.encode(data) for k in m.ALLOWED)
    for report in data.values():
        for obj in report["cells"].values():
            assert set(obj) == {"service", "version", "key", "events", "possible"}
            assert (
                obj["service"] in m.src.q.SERVICES and obj["key"] in m.ALLOWED.values()
            )
            assert all(len(row) == 5 and type(row[1]) is bool for row in obj["events"])
