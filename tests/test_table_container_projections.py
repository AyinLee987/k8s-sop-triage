"""Independent controls for the ordered Deployment projection and its two lossy alternatives."""

import json
from copy import deepcopy
from types import SimpleNamespace

import pytest

from scripts import container_projection_controls as controls
from scripts import endpoint_controls, table_selector_controls


def _synthetic(api, folder, template, arm, pages):
    results = []
    for page in pages:
        for row in page:
            meta = dict(row["metadata"])
            meta["deployment"] = meta.pop("name")
            raw = row["spec"]["template"]["spec"]
            items = raw.get("containers", [])
            if arm == "images":
                meta["images"] = [c["image"] for c in items if "image" in c]
            elif arm == "second":
                meta["second"] = (items[1:2] or [{}])[0].get("image")
            else:
                assert arm == "ordered"
                meta["containers"] = None
                if "containers" in raw:
                    meta["containers"] = [{"name": c["name"], "image": c.get("image")} for c in items]
            results.append(meta)
    return {
        "scope": {
            "namespace": "boutique",
            "resource": "deployments",
            "api_version": "apps/v1",
            "field_selector": None,
            "label_selector": None,
        },
        "notes": [],
        "stderr": None,
        "results": results,
        "total_items_processed": len(results),
        "matches_found": len(results),
    }


def test_all_arms_keep_the_same_objects_across_pages_but_only_one_retains_the_holes(monkeypatch):
    monkeypatch.setattr(controls, "_dispatch", _synthetic)
    result = controls._experiment(None, None, None)
    assert result["counts"] == {"requests": 12, "page_reads": 18, "rows_checked": 72}
    for layout in ("single", "split", "reverse_split"):
        assert result["layouts"][layout] == {
            "no_second": 1,
            "null_second": 4,
            "second_missing_image": 2,
            "second_visible": 4,
            "two_visible_images": 5,
            "unknown_array": 1,
            "wrong_second_from_visible_images": 2,
        }
    assert result["layouts"]["empty"] == {}
    for token in ("private", "spec.template", "store:v1", "mesh:v2", "fixture-", "boutique"):
        assert token not in json.dumps(result)


def test_two_identical_visible_image_lists_can_refer_to_different_second_containers():
    full = controls._fixture("two")
    gap = controls._fixture("middle_gap")
    # Hold identity fixed across two independent fixture worlds.
    gap["metadata"] = deepcopy(full["metadata"])
    for arm in ("images", "second", "ordered"):
        a, b = (controls._expect(obj, arm) for obj in (full, gap))
        assert (a == b) == (arm == "images")
        if arm == "ordered":
            assert a["containers"][1] == {"name": "proxy", "image": "mesh:v2"}
            assert b["containers"][1] == {"name": "aux", "image": None}
            assert b["containers"][2] == a["containers"][1]
            assert "init:" not in json.dumps(b)


@pytest.mark.parametrize(
    "change",
    [
        lambda d: d["results"].reverse(),
        lambda d: d["results"].pop(),
        lambda d: d["results"].append(d["results"][0]),
        lambda d: d["results"][0].update(uid="wrong"),
        lambda d: d["results"][0].update(resourceVersion=1),
        lambda d: d["results"][0].update(namespace="wrong"),
        lambda d: d["results"][0].update(extra=None),
        lambda d: d["results"][1]["containers"].reverse(),
        lambda d: d["results"][1]["containers"][0].update(image="wrong"),
        lambda d: d["results"][3]["containers"].pop(1),
        lambda d: d["results"][3]["containers"][1].pop("image"),
        lambda d: d["results"][3]["containers"][1].update(name="proxy"),
        lambda d: d["results"][-1].update(containers=[]),
        lambda d: d.update(matches_found=True),
        lambda d: d.update(total_items_processed=9),
        lambda d: d.update(stderr="private"),
        lambda d: d["notes"].append("partial"),
        lambda d: d["scope"].update(api_version="other/v1"),
        lambda d: d["scope"].update(resource="pods"),
    ],
)
def test_row_order_identity_type_position_and_total_must_match(change):
    pages = controls._pages("split")
    data = _synthetic(None, None, None, "ordered", pages)
    change(data)
    with pytest.raises(ValueError):
        controls._results(data, pages, "ordered")


@pytest.mark.parametrize("arm", ["images", "second", "ordered"])
@pytest.mark.parametrize("key", ["namespace", "field_selector", "jq_expr", "label_selector", "kind"])
def test_no_other_assignment_reaches_the_shell(monkeypatch, arm, key):
    monkeypatch.setattr(controls.paged, "reply", lambda *args: pytest.fail("unexpected execution"))
    params = controls.queries._compact(controls._fixed(arm))
    params[key] = "private"
    with pytest.raises(ValueError):
        controls._reply(None, None, arm, [], params)


@pytest.mark.parametrize("version", ["jq-1.6", "jq-1.7.1", "jq-1.8.1", "jq-other"])
def test_sandbox_rejects_a_substitute_executable_before_starting_bash(tmp_path, monkeypatch, version):
    for module in (endpoint_controls, table_selector_controls):
        monkeypatch.setattr(module, "sys", SimpleNamespace(platform="linux"))
    binary = tmp_path / "unknown"
    size = endpoint_controls._COMPAT.get(version, endpoint_controls._ASSETS["linux"])[1]
    binary.write_bytes(b"1" * size)
    with (
        pytest.raises(ValueError),
        table_selector_controls._sandbox(binary, query_tools=True, expected=version),
    ):
        pytest.fail("unexpected executable")


@pytest.mark.parametrize("existing", [False, True])
def test_cli_failure_does_not_create_or_replace_a_report(tmp_path, capsys, monkeypatch, existing):
    dest = tmp_path / "check.json"
    if existing:
        dest.write_bytes(b"original")

    def fail(*args):
        assert not existing
        raise ValueError("private")

    monkeypatch.setattr(controls, "reproduce", fail)
    with pytest.raises(SystemExit):
        controls.main(
            ["--source", "private", "--jq16", "a", "--jq171", "b", "--jq181", "c", "--out", str(dest)]
        )
    assert "private" not in capsys.readouterr().err
    assert (dest.read_bytes() == b"original") if existing else not dest.exists()
