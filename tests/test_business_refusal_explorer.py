"""Replaying the experiment must not add observations to the policy's history."""

import json
from copy import deepcopy

import pytest
from test_business_refusal_owner import cohort

from experiments.business import refusal_explorer as view


def test_actual_chronology_order_and_units():
    data = cohort()
    raw = data["trials"][0]
    raw["H111"][2].update(slot_us=239_123)
    original = deepcopy(data)
    (waves,) = view.project(data)["rounds"]
    assert data == original
    assert [len(x["steps"]) - 1 for x in waves.values()] == [3, 1, 4, 5, 6]
    assert [s[0] for s in waves["G011"]["steps"]] == ["baseline", "short_refusal", "short_other", "slot"]
    g, h = (waves[k]["steps"] for k in ("G111", "H111"))
    assert g[:3] == h[:3]
    assert g[3] == ["short_both", 6, [6] * 3]
    assert h[3] == ["short_both", 6, [246] * 3]
    assert h[4] == ["slot", None, [240, 239.123, 240]]
    assert h[5:] == [["release_background", 246, [246] * 3], ["release_and_other", 246, [6] * 3]]
    assert waves["H111"]["verdict"] == "background_and_other"


def test_bound_multi_run_output_and_no_overwrite(tmp_path):
    a, b = cohort(), cohort()
    b["trials"][0]["G111"][1]["http_ms"] = 251
    files = []
    for name, run in zip(("alpha", "beta"), (a, b), strict=True):
        path = tmp_path / f"secret-{name}.json"
        path.write_text(json.dumps(run), encoding="utf8")
        files.append(str(path))
    dest = tmp_path / "out.html"
    view.main(files + ["--out", str(dest)])
    page = dest.read_text(encoding="utf8")
    rows = json.loads(page.split('id="data">')[1].split("</script>")[0])
    assert rows == [view.project(a), view.project(b)]
    assert rows[0] != rows[1]
    assert "secret-" not in page and "<!--OBSERVATIONS-->" not in page
    assert "barrier_us" not in page and "revision" not in page and "https:" not in page
    with pytest.raises(FileExistsError):
        view.main(files + ["--out", str(dest)])


@pytest.mark.parametrize("bad", ["empty", "many", "unknown", "unread"])
def test_only_closed_calibrated_batches(bad):
    runs = [cohort()]
    if bad == "empty":
        runs.clear()
    elif bad == "many":
        runs *= 9
    elif bad == "unknown":
        runs[0]["version"] = 3
    else:
        runs[0]["trials"][0]["H000"][0]["tag"] = "</script>"
    with pytest.raises(ValueError):
        view.render(runs)
