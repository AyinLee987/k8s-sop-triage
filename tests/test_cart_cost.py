"""Accounting uses the serialized arguments and full reply, shared only within a page."""

import json
from uuid import UUID

from test_cart_filter import lines
from test_cart_focus_experiment import _stub

from experiments.business import cart_cost as cost


def test_id_length_control_only_changes_one_field_per_row():
    before = lines()
    after = cost._longer_ids(before)
    assert len(after) == len(before)
    identities = {}
    for old, new in zip(before, after):
        a, b = json.loads(old), json.loads(new)
        name = a.pop("http.req.id")
        key = b.pop("http.req.id")
        assert key == identities.setdefault(name, key) and str(UUID(key)) == key
        assert a == b
    assert len(set(identities.values())) == 5


def test_meter_counts_echo_footer_and_arguments_as_two_serialized_fields():
    page = ({"filter": "example", "limit": 3}, "the log body", [0])
    usage = cost._meter(page, len)
    req, reply = cost.trial._exchange(page, "second")
    assert usage["args"] == len(req["tool_calls"][0]["function"]["arguments"])
    assert usage["reply"] == len(reply["content"]) > usage["body_alone"]
    assert usage["total"] == usage["args"] + usage["reply"]


def test_reuse_charges_each_unique_query_once_per_page_without_changing_hits(monkeypatch):
    _stub(monkeypatch)
    report = cost.experiment(None, lines(), len)
    for p in report.values():
        assert p["pages"] == 32 and p["targets"] == 88
        separate, shared = p["separate_targets"], p["shared_by_page"]
        assert separate["id"] == shared["id"]
        for arm, n in (("larger", 0), ("events", 16), ("id", 88), ("all_events", 88)):
            assert separate[arm]["lookups"] == 88
            assert shared[arm]["lookups"] == (88 if arm == "id" else 32)
            assert separate[arm]["target_recovered"] == shared[arm]["target_recovered"] == n
            for bucket in (separate, shared):
                usage = bucket[arm]
                assert usage["total"] == usage["args"] + usage["reply"]
        assert separate["all_events"]["rows"] == 792
        assert shared["all_events"]["rows"] == 288
        assert 0 < p["optional_hint"]["shared_by_page"] < p["optional_hint"]["separate_targets"]
    assert report["uuid"]["separate_targets"]["id"]["args"] > report["short"]["separate_targets"]["id"]["args"]
