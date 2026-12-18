"""Offline controls for the recommendation timing experiment. No Go cache required."""

import json
from hashlib import sha256
from pathlib import Path
from types import SimpleNamespace

import pytest

from experiments.business import recommendation_wait as wait


@pytest.fixture
def rows():
    def trial(name, reply=0, detail=0, write=0):
        total = reply + 5 * detail + write
        return {
            "case": name,
            "http_status": 200,
            "displayed": 4,
            "request_ms": total,
            "marker_to_complete_ms": total,
            "marker_to_list_reply_ms": reply,
            "list_reply_to_last_detail_ms": detail * 5,
            "last_detail_to_complete_ms": write,
            "detail_rpc_ms": [detail] * 5,
        }

    # Use a different total than the actual Go experiment.
    return [
        trial("control"),
        trial("list_reply", reply=750),
        trial("five_details", detail=150),
        trial("first_write", write=750),
    ]


def test_both_intermediate_events_are_needed(rows):
    wait._check(rows[::-1])
    _, reply, details, write = rows
    assert details["marker_to_list_reply_ms"] == write["marker_to_list_reply_ms"]
    assert reply["last_detail_to_complete_ms"] == details["last_detail_to_complete_ms"]


def test_swapped_trial_labels_cannot_support_the_claim(rows):
    rows[1]["case"], rows[2]["case"] = rows[2]["case"], rows[1]["case"]
    with pytest.raises(ValueError):
        wait._check(rows)


@pytest.mark.parametrize(
    ("index", "changes"),
    [
        (0, {"request_ms": 750}),
        (0, {"request_ms": False}),
        (0, {"detail_rpc_ms": [False] * 5}),
        (0, {"case": []}),
        (0, {"detail_rpc_ms": (0,) * 5}),
        (0, {"extra": "unverified"}),
        (1, {"marker_to_list_reply_ms": 750.0}),
        (2, {"detail_rpc_ms": [150.0] * 5}),
        (1, {"case": "five_details"}),
        (1, {"http_status": 500}),
        (1, {"displayed": 5}),
        (2, {"request_ms": 751}),
        (2, {"detail_rpc_ms": [150] * 4}),
        (2, {"detail_rpc_ms": [0, 300, 150, 150, 150]}),
        (3, {"last_detail_to_complete_ms": 1}),
        # Same observation as list_reply, even with both timestamps.
        (3, {"marker_to_list_reply_ms": 750, "last_detail_to_complete_ms": 0}),
        # The list-reply timestamp alone now separates all three.
        (3, {"marker_to_list_reply_ms": 250, "last_detail_to_complete_ms": 500}),
    ],
)
def test_counterexample_requires_equal_totals_and_distinct_stages(rows, index, changes):
    rows[index].update(changes)
    with pytest.raises(ValueError):
        wait._check(rows)


@pytest.fixture
def source(tmp_path, monkeypatch):
    files = {
        "src/frontend/deployment_details.go": b"func init() { go loadDeploymentDetails() }\n",
        "src/frontend/handlers.go": b"unchanged handler",
        "src/frontend/rpc.go": b"unchanged RPCs",
    }
    for name, data in files.items():
        path = tmp_path / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(data)
    lock = {name: sha256(data).hexdigest() for name, data in files.items()}
    lock["src/checkoutservice/main.go"] = "not needed"
    monkeypatch.setattr(wait.upstream, "LOCK", lock)
    monkeypatch.setattr(
        wait.upstream, "urlopen", lambda *_a, **_kw: pytest.fail("network")
    )
    return tmp_path


def test_hash_mismatch_stops_before_launch(source, monkeypatch):
    (source / "src/frontend/rpc.go").write_bytes(b"changed")
    monkeypatch.setattr(
        wait.subprocess, "run", lambda *_a, **_kw: pytest.fail("Go launched")
    )
    with pytest.raises(ValueError, match="SHA-256 mismatch"):
        wait.run(source)


def test_offline_go_launch_and_only_confirmed_aggregate_output(
    source, monkeypatch, rows
):
    monkeypatch.setenv("HTTPS_PROXY", "must-not-be-forwarded")
    monkeypatch.setenv("PACKAGING_SERVICE_URL", "must-not-be-forwarded")
    monkeypatch.setenv("GOFLAGS", "-mod=mod")
    name = "TestRecommendationWait"
    launched = []

    def fake_run(cmd, *, cwd, env, **kwargs):
        launched.append(cwd)
        assert cwd != source / "src/frontend"
        for filename in ("handlers.go", "rpc.go"):
            assert (cwd / filename).read_bytes() == (
                source / "src/frontend" / filename
            ).read_bytes()
        assert (
            "loadDeploymentDetails()" not in (cwd / "deployment_details.go").read_text()
        )
        assert not {"HTTPS_PROXY", "GOFLAGS", "PACKAGING_SERVICE_URL"} & env.keys()
        assert all(
            env[k] == "off"
            for k in ("GOPROXY", "GOSUMDB", "GOWORK", "GOENV", "GOTELEMETRY")
        )
        assert env["GOTOOLCHAIN"] == "local" and env["CGO_ENABLED"] == "0"
        assert cmd[:3] == ["go", "test", "-json"] and cmd[-1] == "."
        assert {
            "-count=1",
            "-mod=readonly",
            "-buildvcs=false",
            f"-run=^{name}$",
        } <= set(cmd)
        path = Path(
            next(arg.split("=", 1)[1] for arg in cmd if arg.startswith("-overlay="))
        )
        files = json.loads(path.read_bytes())["Replace"]
        overlay = Path(wait.__file__).resolve().with_name("overlay")
        assert files == {
            str(cwd / file): str(overlay / file)
            for file in ("product_route_test.go", "recommendation_wait_test.go")
        }
        assert all(Path(file).is_file() for file in files.values())
        events = [
            {
                "Action": "output",
                "Test": "TestProductRoute",
                "Output": "RECOMMENDATION_WAIT []\n",
            },
            {"Action": "output", "Test": name, "Output": "RECOMMENDATION_WAIT "},
            {"Action": "output", "Test": name, "Output": json.dumps(rows) + "\n"},
            {"Action": "pass", "Test": name},
        ]
        return SimpleNamespace(
            returncode=0, stdout="\n".join(map(json.dumps, events)).encode()
        )

    monkeypatch.setattr(wait.subprocess, "run", fake_run)
    assert wait.run(source / "src") == {
        "revision": wait.upstream.REVISION,
        "clock": "testing/synctest",
        "cases": rows,
    }
    assert len(launched) == 1 and not launched[0].exists()
    assert (
        b"go loadDeploymentDetails()"
        in (source / "src/frontend/deployment_details.go").read_bytes()
    )
