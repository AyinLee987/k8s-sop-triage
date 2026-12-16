"""Fixed EndpointSlice controls. The test runner simulates only two literal projections."""

import json
from contextlib import contextmanager
from copy import deepcopy
from types import SimpleNamespace

import pytest

from scripts import endpoint_overlap_controls as controls


def _encode(rows):
    return "".join(json.dumps(row) + "\n" for row in rows).encode()


def _fake_run(code, payload):
    direct = (
        '.items[] | {svc: .metadata.labels["kubernetes.io/service-name"], '
        "endpoints: [.endpoints[]? | {addr: .addresses, ready: .conditions.ready, target: .targetRef.name}]}"
    )
    forged = direct.replace("kubernetes.io/", "example.org/")
    assert code in (direct, forged, "[" + direct + "]", "[" + forged + "]")
    key = "example.org/service-name" if forged in code else "kubernetes.io/service-name"
    source = json.loads(payload)
    assert source["kind"] == "EndpointSliceList" and source["apiVersion"] == "discovery.k8s.io/v1"
    rows = []
    for item in source["items"]:
        assert item["kind"] == "EndpointSlice" and item["apiVersion"] == "discovery.k8s.io/v1"
        assert item["metadata"]["namespace"] == "boutique" and item["addressType"] in ("IPv4", "IPv6")
        members = []
        for entry in item["endpoints"]:
            members.append(
                {
                    "addr": entry["addresses"],
                    "ready": entry["conditions"]["ready"],
                    "target": entry["targetRef"]["name"],
                }
            )
        rows.append({"svc": item["metadata"]["labels"][key], "endpoints": members})
    return SimpleNamespace(returncode=0, stdout=_encode([rows] if code.startswith("[") else rows), stderr=b"")


def test_pairs_change_without_changing_address_or_name_sets():
    fixtures = {label: items for label, _, items, _ in controls._cases()}
    shared = fixtures["shared"]
    assert shared[0]["endpoints"] == shared[1]["endpoints"]
    crossed = deepcopy(shared)
    a, b = crossed[1]["endpoints"]
    assert a["addresses"] != b["addresses"] and a["targetRef"] != b["targetRef"]
    a["addresses"], b["addresses"] = b["addresses"], a["addresses"]
    assert fixtures["crossed_addresses"] == crossed
    opposite = deepcopy(shared)
    opposite[0]["endpoints"][1]["conditions"]["ready"] = False
    opposite[1]["endpoints"][0]["conditions"]["ready"] = False
    assert fixtures["opposite_readiness"] == opposite
    repeated = fixtures["repeated_slices"]
    assert repeated[:2] == shared
    assert len({s["metadata"]["name"] for s in repeated}) == len(repeated) == 6
    for original, duplicate, dual in zip(shared, repeated[2:4], repeated[4:], strict=True):
        assert duplicate["metadata"]["labels"] == original["metadata"]["labels"]
        assert duplicate["endpoints"] == original["endpoints"][:1]
        assert dual["metadata"]["labels"] == original["metadata"]["labels"]
        assert dual["addressType"] == "IPv6"
        assert dual["endpoints"] == [{**original["endpoints"][0], "addresses": ["2001:db8::10"]}]


def test_every_order_and_form_can_produce_identical_rows_under_another_label():
    observed = {}

    def run(code, payload):
        result = _fake_run(code, payload)
        items = json.loads(payload)["items"]
        key = (code, json.dumps(items, sort_keys=True))
        assert key not in observed
        observed[key] = result.stdout
        return result

    report = controls.experiment(run)
    assert len(observed) == 24
    for label, expression, items, _ in controls._cases():
        if label == "other_label":
            assert {row["metadata"]["labels"]["kubernetes.io/service-name"] for row in items} == {
                "paymentservice"
            }
        for order in (items, items[::-1]):
            for code in (expression, "[" + expression + "]"):
                output = observed[code, json.dumps(order, sort_keys=True)]
                if label == "other_label":
                    genuine = next(c[2] for c in controls._cases() if c[0] == "shared")
                    src = genuine if order == items else genuine[::-1]
                    direct = code.replace("example.org/", "kubernetes.io/")
                    assert observed[direct, json.dumps(src, sort_keys=True)] == output
    empty = {"runs": 4, "verified": 4, "abstained": 0, "pairs": 0, "expected_same_app": 0, "shared_targets": 0}
    shared = dict(empty, pairs=4, shared_targets=8)
    assert report == {
        "version": 1,
        "cases": 6,
        "orders": 2,
        "forms": 2,
        "counts": {
            "runs": 24,
            "verified": 20,
            "abstained": 4,
            "pairs": 12,
            "expected_same_app": 4,
            "shared_targets": 20,
        },
        "by_case": {
            "shared": shared,
            "crossed_addresses": empty,
            "opposite_readiness": empty,
            "frontend_alias": dict(empty, pairs=4, expected_same_app=4, shared_targets=4),
            "repeated_slices": shared,
            "other_label": dict(empty, verified=0, abstained=4),
        },
    }


@pytest.mark.parametrize(
    "damage", ["exit", "stderr", "partial", "reorder", "ready_type", "target", "addr", "duplicate"]
)
def test_invalid_execution_or_projection_withholds_the_entire_result(damage):
    def run(code, payload):
        result = _fake_run(code, payload)
        rows = [json.loads(line) for line in result.stdout.splitlines()]
        member = rows[0]["endpoints"][0]
        if damage == "exit":
            result.returncode = 1
        elif damage == "stderr":
            result.stderr = b"warning"
        elif damage == "partial":
            rows.pop()
        elif damage == "reorder":
            rows.reverse()
        elif damage == "ready_type":
            member["ready"] = 1
        elif damage == "target":
            member["target"] = "other"
        elif damage == "addr":
            member["addr"] = ["192.0.2.99"]
        elif damage == "duplicate":
            result.stdout = result.stdout.replace(b'{"svc":', b'{"svc":"wrong", "svc":', 1)
            return result
        result.stdout = _encode(rows)
        return result

    with pytest.raises(ValueError):
        controls.experiment(run)


@pytest.mark.parametrize(
    "damage", ["pair_order", "same_app", "bool_count", "recount", "ignore_empty", "accept_forgery"]
)
def test_check_individual_pair_fields_and_distinguish_abstaining_from_no_pairs(monkeypatch, damage):
    summarize = controls.endpoint_overlap.summarize

    def wrong(params, data):
        view = summarize(params, data)
        if view is None:
            return {"pairs": []} if damage == "accept_forgery" else None
        if not view["pairs"]:
            return None if damage == "ignore_empty" else view
        pair = view["pairs"][0]
        if damage == "pair_order":
            pair["services"] = pair["services"][::-1]
        elif damage == "same_app":
            pair["expected_same_app"] = int(pair["expected_same_app"])
        elif damage == "bool_count" and pair["shared_targets"] == 1:
            pair["shared_targets"] = True
        elif damage == "recount" and data["total_items_processed"] == 6:
            pair["shared_targets"] += 1
        return view

    monkeypatch.setattr(controls.endpoint_overlap, "summarize", wrong)
    with pytest.raises(ValueError):
        controls.experiment(_fake_run)


def test_cli_uses_verified_runner_and_never_overwrites(monkeypatch, tmp_path, capsys):
    opened = []

    @contextmanager
    def verified(path):
        opened.append(path)
        yield _fake_run

    monkeypatch.setattr(controls.controls, "_verified_jq", verified)
    jq, out = tmp_path / "fake", tmp_path / "new.json"
    args = ["--jq", str(jq), "--out", str(out)]
    assert controls.main(args) == 0
    report = controls.experiment(_fake_run)
    assert json.loads(capsys.readouterr().out) == report["counts"]
    with pytest.raises(SystemExit) as error:
        controls.main(args)
    assert error.value.code == 2 and opened == [jq]
    assert json.loads(out.read_text(encoding="utf8")) == report


def test_late_failure_withholds_partial_report_and_diagnostics(monkeypatch, tmp_path, capsys):
    @contextmanager
    def verified(_path):
        def run(code, payload):
            if controls._OTHER_LABEL in code:
                raise ValueError("unexpected fixture detail")
            return _fake_run(code, payload)

        yield run

    monkeypatch.setattr(controls.controls, "_verified_jq", verified)
    out = tmp_path / "new.json"
    with pytest.raises(SystemExit) as error:
        controls.main(["--jq", "fake", "--out", str(out)])
    assert error.value.code == 2 and not out.exists()
    captured = capsys.readouterr()
    assert not captured.out and "unexpected fixture detail" not in captured.err
