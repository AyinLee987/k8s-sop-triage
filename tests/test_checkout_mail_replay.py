"""Synthetic R172 receipts and cumulative probe windows only."""

import json
from copy import deepcopy

import pytest
from test_checkout_receiver_replay import source as source  # noqa: PLC0414

from scripts import checkout_mail_replay as mail


@pytest.fixture
def orders(source):
    source["windows"] = source["windows"][:5]
    source["confirmations"] = [0, 2, 28, 54, 80, 106, 132]
    for item, code in zip(source["windows"], "-E-E-", strict=True):
        item["delay"] = None if code == "-" else code
        item["queue"] = None if code == "-" else {"packets": 50, "drops": 0}
        for when in ("before", "after"):
            values = item[when]["values"]
            # E stays fast even during the interventions.
            values["E"] = dict(values["B"], uid="E", pod="email-live")
    return source


def test_retains_all_observed_speeds(orders):
    saved = deepcopy(orders)
    views = mail.replay(orders)
    assert orders == saved
    assert [v["stage"] for v in views] == [1, 2, 3, 4, 5]
    assert all(v["physical"].keys() == set("ABTPXQLME") for v in views)
    assert all(v["physical"]["E"]["decision"] == "fast" for v in views)
    assert views[1]["A"]["whole_ms"] == 210


def test_partial_needs_complete_windows_and_matching_receipts(orders):
    orders["windows"] = orders["windows"][:2]
    with pytest.raises(ValueError):
        mail.replay(orders, partial=True)
    orders["confirmations"] = orders["confirmations"][:4]
    assert len(mail.replay(orders, partial=True)) == 2
    with pytest.raises(ValueError):
        mail.replay(orders)
    orders["windows"][-1]["completed"] = False
    with pytest.raises(ValueError):
        mail.replay(orders, partial=True)


@pytest.mark.parametrize(
    "fault",
    [
        lambda w: w["after"]["values"].pop("E"),
        lambda w: w["after"]["values"]["E"].update(uid="A"),
        lambda w: w["before"]["values"]["M"].update(epoch="2"),
        lambda w: w["after"]["values"]["E"].update(le25=99),
        lambda w: w["after"]["values"]["E"].update(failed=1),
        lambda w: w["before"]["values"]["E"].update(
            count=6, success=6, inf=6, le=6, le25=6, total=0.06
        ),
        lambda w: w["after"].update(at=174),
        lambda w: w["before"].update(at=94),
        lambda w: w["before"].update(took=18),
        lambda w: w["queue"].update(drops=1),
        lambda w: w["queue"].update(packets=0),
        lambda w: w.update(delay="L"),
        lambda w: w["clocks"][1].__setitem__(3, 0),
        lambda w: w["payload"][2][-1].__setitem__(5, False),
    ],
)
def test_invalid_coverage_or_identity(orders, fault):
    fault(orders["windows"][1])
    with pytest.raises(ValueError):
        mail.replay(orders)


def write(path, obj):
    path.write_text(json.dumps(obj), encoding="utf8")


@pytest.fixture
def folder(tmp_path, orders):
    (tmp_path / "name").write_text("synthetic", encoding="utf8")
    (tmp_path / "progress").write_text(
        "1 finished\n2 removed synthetic\n3 original identity intact\n",
        encoding="utf8",
    )
    for i, n in enumerate(orders["confirmations"], -1):
        name = "dummy.json" if i < 0 else f"dummy-{i}.json"
        write(tmp_path / name, {"dummy": True, "received": n})
    for i, item in enumerate(deepcopy([orders["check"], *orders["windows"]])):
        for tick in item["clocks"]:
            tick[2] += 10**15
            tick[3] += 10**15
        if i == 0:
            write(tmp_path / "smoke.json", item)
            continue
        for when in ("before", "after"):
            item[when]["at"] += 5000
            for side, sample in item[when]["values"].items():
                sample.update(
                    uid=f"original-{side}", epoch="512", namespace="synthetic"
                )
        item["readings"] = {
            k: mail.live.compare(
                item["before"]["values"][k], item["after"]["values"][k]
            )
            for k in mail.WATCH
        }
        write(tmp_path / f"window-{i}.json", item)
    return tmp_path


def test_private_reconstruction_and_cli(folder, orders, monkeypatch, capsys):
    assert mail.export(folder) == orders
    path = folder / "public.json"
    write(path, orders)
    monkeypatch.setattr(mail, "FILE", path)
    monkeypatch.setattr("sys.argv", ["replay", "--verify-private", str(folder)])
    mail.main()
    assert (
        json.loads(capsys.readouterr().out)["confirmations"] == orders["confirmations"]
    )
    orders["windows"][1]["queue"]["packets"] += 1
    write(path, orders)
    with pytest.raises(ValueError):
        mail.main()


def test_prefix_does_not_require_later_evidence_or_cleanup(folder):
    (folder / "progress").write_text("1 finished\n", encoding="utf8")
    with pytest.raises(ValueError):
        mail.export(folder)
    write(folder / "dummy-3.json", {})
    assert mail.export(folder, upto=2)["confirmations"] == [0, 2, 28, 54]


def test_stable_but_shared_identity_rejected(folder):
    for path in folder.glob("window-*.json"):
        raw = mail.timing.read(path)
        for when in ("before", "after"):
            raw[when]["values"]["E"]["uid"] = raw[when]["values"]["A"]["uid"]
        write(path, raw)
    with pytest.raises(ValueError):
        mail.export(folder)


@pytest.mark.parametrize(
    ("file", "change"),
    [
        ("dummy.json", lambda obj: obj.update(received=False)),
        ("dummy-0.json", lambda obj: obj.update(dummy=1)),
        ("dummy-1.json", lambda obj: obj.update(received=27)),
        ("dummy-2.json", lambda obj: obj.update(received=54.0)),
        ("dummy-5.json", lambda obj: obj.update(extra=True)),
        (
            "window-1.json",
            lambda obj: obj["before"]["values"]["E"].update(uid="original-A"),
        ),
        ("window-3.json", lambda obj: obj["after"]["values"]["E"].update(epoch="513")),
        ("window-4.json", lambda obj: obj["readings"]["E"].update(count=6)),
        ("window-5.json", lambda obj: obj["readings"]["E"].update(failed=False)),
    ],
)
def test_private_mismatch_stops_release(folder, file, change):
    path = folder / file
    raw = mail.timing.read(path)
    change(raw)
    write(path, raw)
    with pytest.raises(ValueError):
        mail.export(folder)
