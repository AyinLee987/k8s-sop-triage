"""Offline checks for the temporary checkout overlay and its aggregate contract."""

import json
from hashlib import sha256
from pathlib import Path
from types import SimpleNamespace

import pytest

from experiments.business import checkout_context as ctx


def _source(tmp_path, monkeypatch, original=ctx._OLD):
    source = tmp_path / "cache"
    main = source / ctx.upstream.CHECKOUT / "main.go"
    main.parent.mkdir(parents=True)
    main.write_bytes((original + "\n").encode())
    lock = {
        main.relative_to(source).as_posix(): sha256(main.read_bytes()).hexdigest(),
        "src/frontend/go.mod": "ignored",
    }
    monkeypatch.setattr(ctx.upstream, "LOCK", lock)
    return source, main


def _data(forward):
    methods = [
        "GetCart",
        "GetProduct",
        "Convert",
        "GetQuote",
        "Convert",
        "Charge",
        "ShipOrder",
        "EmptyCart",
        "SendOrderConfirmation",
    ]
    return {
        "orders": [
            [
                {"method": m, "parent": m != "Convert" or forward, "deadline": m != "Convert" or forward}
                for m in methods
            ]
            for _ in range(8)
        ],
        "trace_counts": [1 if forward else 3] * 8,
    }


@pytest.mark.parametrize("forward", [True, False])
def test_offline_invocation_edits_only_the_verified_temporary_copy(tmp_path, monkeypatch, forward):
    source, original = _source(tmp_path, monkeypatch)
    before = original.read_bytes()
    monkeypatch.setenv("EXTERNAL_TOKEN", "private")
    monkeypatch.setenv("GOPROXY", "private")
    monkeypatch.setenv("GOFLAGS", "-race")
    touched = []

    def run(cmd, *, cwd, env, check, stdout, timeout):
        assert cwd != original.parent and stdout == ctx.subprocess.PIPE and not check and timeout <= 300
        assert cmd[:3] == ["go", "test", "-json"] and "-mod=readonly" in cmd and "-buildvcs=false" in cmd
        assert "-run=^TestOrderContext$" in cmd and "-count=1" in cmd
        assert not {"GOFLAGS", "EXTERNAL_TOKEN"} & env.keys()
        assert env["GOPROXY"] == env["GOSUMDB"] == env["GOENV"] == env["GOWORK"] == env["GOTELEMETRY"] == "off"
        assert env["GOTOOLCHAIN"] == "local"
        assert (cwd / "main.go").read_bytes() == ((ctx._NEW if forward else ctx._OLD) + "\n").encode()
        (mapping,) = [Path(s.partition("=")[2]) for s in cmd if s.startswith("-overlay=")]
        targets = json.loads(mapping.read_bytes())["Replace"]
        assert list(targets) == [str(cwd / "checkout_context_test.go")]
        assert Path(next(iter(targets.values()))).is_file()
        touched.append(cwd)
        row = {
            "Test": "TestOrderContext",
            "Action": "output",
            "Output": "ORDER_CONTEXT " + json.dumps(_data(forward)) + "\n",
        }
        stream = json.dumps(row) + "\n" + json.dumps({"Test": "TestOrderContext", "Action": "pass"}) + "\n"
        return SimpleNamespace(returncode=0, stdout=stream.encode())

    monkeypatch.setattr(ctx.subprocess, "run", run)
    got = ctx._check(ctx._run(source / "src", forward), forward)
    assert got["currency_calls"] == 16 and got["calls"] == 72
    assert got["currency_on_order_trace"] == (16 if forward else 0)
    assert got["same_trace"] == got["with_deadline"] == (72 if forward else 56)
    assert original.read_bytes() == before and len(touched) == 1 and not touched[0].exists()


@pytest.mark.parametrize("issue", ["modified", "already", "duplicate", "wrong_arm", "bad_probe"])
def test_never_run_against_unverified_or_unexpected_source(tmp_path, monkeypatch, issue):
    text = {"already": ctx._NEW, "duplicate": ctx._OLD * 2}.get(issue, ctx._OLD)
    source, main = _source(tmp_path, monkeypatch, text)
    if issue == "modified":
        main.write_bytes(b"changed")
    monkeypatch.setattr(ctx.subprocess, "run", lambda *a, **k: pytest.fail("must not invoke Go"))
    with pytest.raises((ValueError, KeyError)):
        ctx._run(
            source, 1 if issue == "wrong_arm" else True, "bad" if issue == "bad_probe" else "TestOrderContext"
        )


@pytest.mark.parametrize("forward", [True, False])
@pytest.mark.parametrize(
    "issue", ["parent", "deadline", "missing", "new", "swapped", "count", "type", "identifiers"]
)
def test_reject_missing_or_shifted_receivers_and_unexpected_data(forward, issue):
    data = _data(forward)
    order = data["orders"][4]
    if issue in ("parent", "deadline"):
        order[4][issue] = not order[4][issue]
    if issue == "missing":
        order.pop()
    if issue == "swapped":
        order[2], order[3] = order[3], order[2]
    if issue == "new":
        order.append(order[0])
    if issue == "count":
        data["trace_counts"][3] += 1
    if issue == "type":
        order[0]["deadline"] = 1
    if issue == "identifiers":
        order[0]["trace_id"] = "private"
    with pytest.raises(ValueError):
        ctx._check(data, forward)


def test_missing_source_fails_without_a_partial_report(tmp_path, capsys):
    with pytest.raises(SystemExit) as problem:
        ctx.main(["--source", str(tmp_path)])
    assert problem.value.code == 2
    out = capsys.readouterr()
    assert not out.out and str(tmp_path) not in out.err


def _cancelled(forward):
    rows = []
    for _ in range(4):
        for target in ("item", "shipping"):
            for phase, counts in [
                ("control", (1, 1, 0, 1, 1)),
                ("before_send", (0, 0, 0, 0, 0) if forward else (1, 1, 0, int(target == "shipping"), 0)),
                ("in_flight", (1, 0, 1, 0, 0) if forward else (1, 1, 0, int(target == "shipping"), 0)),
            ]:
                rows.append(
                    {
                        "target": target,
                        "phase": phase,
                        "order": "OK" if phase == "control" else "Internal",
                        **dict(
                            zip(
                                ("reached", "finished", "interrupted", "charge_attempts", "charge_arrivals"),
                                counts,
                                strict=True,
                            )
                        ),
                    }
                )
    return rows


@pytest.mark.parametrize("forward", [True, False])
def test_attempts_and_arrivals_are_separate_in_cancelled_orders(forward):
    data = ctx._cancel_check(_cancelled(forward), forward)
    assert len(data) == 6 and all(row["orders"] == 4 for row in data)
    orders = [r for r in data if r["phase"] != "control"]
    assert sum(r["charge_arrivals"] for r in orders) == 0
    assert sum(r["charge_attempts"] for r in orders) == (0 if forward else 8)
    assert sum(r["finished"] for r in orders) == (0 if forward else 16)
    assert sum(r["interrupted"] for r in orders) == (8 if forward else 0)


@pytest.mark.parametrize("forward", [True, False])
@pytest.mark.parametrize(
    ("pos", "key", "value"),
    [
        (1, "phase", "control"),
        (3, "target", "item"),
        (5, "order", "Canceled"),
        (7, "finished", True),
        (9, "charge_attempts", 0),
        (11, "charge_arrivals", 1),
        (14, "reached", 0),
        (18, "interrupted", 1),
        (22, "trace_id", "private"),
    ],
)
def test_each_receiver_and_each_repeat_must_agree(forward, pos, key, value):
    data = _cancelled(forward)
    data[pos][key] = value
    with pytest.raises(ValueError):
        ctx._cancel_check(data, forward)


def test_cancellation_is_opt_in(monkeypatch, capsys, tmp_path):
    probes = []

    def run(source, forward, name="TestOrderContext"):
        probes.append((name, forward))
        assert source == tmp_path
        return _data(forward) if name == "TestOrderContext" else _cancelled(forward)

    monkeypatch.setattr(ctx, "_run", run)
    ctx.main(["--source", str(tmp_path)])
    assert json.loads(capsys.readouterr().out)["original"]["calls"] == 72
    ctx.main(["--source", str(tmp_path), "--cancel"])
    assert len(json.loads(capsys.readouterr().out)["original"]) == 6
    assert probes == [
        (name, arm) for name in ("TestOrderContext", "TestOrderCancellation") for arm in (False, True)
    ]
