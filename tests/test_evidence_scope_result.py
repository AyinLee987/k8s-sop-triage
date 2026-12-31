from scripts import evidence_scope_result as r
from scripts import liveness_trace as ui


def test_primary_denominator_and_discovery_exclusion():
    x = r.verified()["scores"]
    assert x["primary"]["rows"] == 100
    assert x["example"]["rows"] == 10
    assert x["all"]["occurrences"]["all"]["n"] == 69
    assert x["all"]["unique"]["all"]["n"] == 21
    assert (
        x["primary"]["occurrences"]["all"]["n"]
        + x["example"]["occurrences"]["all"]["n"]
        == 69
    )


def test_lookup_requires_both_reference_and_chosen_service():
    views = ui.frames()
    for view in views.values():
        for table in (view["votes"], view["follow"]["votes"]):
            for vote in table.values():
                for name, n, *_ in vote or []:
                    src = view["sources"][f"{n}/{name}"]
                    assert src["location"] in {"panel", "args", "body", "both", "none"}
    assert views["FL10"]["sources"]["114/shippingservice"]["status"] == "no_probe"
    for name in ("cartservice", "paymentservice"):
        item = views["FV08"]["sources"][f"8/{name}"]
        assert item["source"] == "checkoutservice"
        assert item["location"] == "none"
