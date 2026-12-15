"""Offline checks for the two currency scheduling counterexamples."""

import json
import os
import shutil
import subprocess
from hashlib import sha256
from pathlib import Path
from types import SimpleNamespace

import pytest

from experiments.business import currency_pause as pause

# Deliberately unexecutable startup around four synthetic, independently pinned
# handlers. Real v0.10.3 source and npm dependencies are not needed in CI.
FIXTURE = """
throw new Error('startup must never run');
function _getCurrencyData (callback) {
  callback(require('./data/currency_conversion.json'));
}
function _carry (n) {
  return {units: Math.floor(n), nanos: (n % 1) * 1e9};
}
function getSupportedCurrencies (call, callback) {
  logger.info('Getting supported currencies...');
  _getCurrencyData(data => callback(null, {currency_codes: Object.keys(data)}));
}
function convert (call, callback) {
  const {from, to_code} = call.request;
  _getCurrencyData(data => {
    const n = (+from.units + from.nanos / 1e9) * data[to_code] / data[from.currency_code];
    logger.info('conversion request successful');
    callback(null, {..._carry(n), currency_code: to_code});
  });
}
function main () {
  throw new Error('server must never start');
}
main();
"""


def pin(tmp_path, monkeypatch, code=FIXTURE):
    path = tmp_path / pause.SOURCE
    path.parent.mkdir(parents=True)
    path.write_bytes(code.encode())
    monkeypatch.setattr(pause, "DIGEST", sha256(path.read_bytes()).hexdigest())
    return path


@pytest.fixture
def node26():
    node = shutil.which("node")
    if node is None:
        pytest.skip("requires Node 26+ for the network-denied JS runner")
    env = {k: os.environ[k] for k in ("SYSTEMROOT", "WINDIR") if k in os.environ}
    version = subprocess.check_output([node, "--version"], env=env, timeout=10)
    if int(version.removeprefix(b"v").split(b".")[0]) < 26:
        pytest.skip("requires Node 26+ for the network-denied JS runner")


def test_changed_source_rejected_without_node(tmp_path, monkeypatch):
    path = tmp_path / pause.SOURCE
    path.parent.mkdir(parents=True)
    path.write_bytes(FIXTURE.encode())
    monkeypatch.setattr(pause.shutil, "which", lambda *_: pytest.fail("looked up Node"))
    with pytest.raises(ValueError, match="source mismatch"):
        pause.run(tmp_path)


def test_missing_runtime(tmp_path, monkeypatch):
    pin(tmp_path, monkeypatch)
    monkeypatch.setattr(pause.shutil, "which", lambda *_: None)
    with pytest.raises(RuntimeError, match="Node 26"):
        pause.run(tmp_path)


def test_failed_run_has_no_network_grant_and_cleans_up(tmp_path, monkeypatch):
    original = pin(tmp_path, monkeypatch)
    monkeypatch.setattr(pause.shutil, "which", lambda *_: "node")
    monkeypatch.setenv("NODE_OPTIONS", "--invalid-node-option")
    monkeypatch.setenv("NODE_PATH", "unused")
    seen = []

    def failed(cmd, *, env, cwd, **kwargs):
        seen.append(cwd)
        copy = cwd / "server.js"
        assert copy != original and copy.read_bytes() == original.read_bytes()
        assert cmd[:3] == ["node", "--permission", f"--allow-fs-read={copy}"]
        assert Path(cmd[3]).name == "currency_pause.cjs"
        assert cmd[4:] == [pause.DIGEST]
        assert not {"NODE_OPTIONS", "NODE_PATH"} & env.keys()
        assert kwargs["stdin"] == subprocess.DEVNULL and kwargs["timeout"] > 0
        return SimpleNamespace(returncode=1, stdout=b"{}", stderr=b"handler failed")

    monkeypatch.setattr(pause.subprocess, "run", failed)
    with pytest.raises(RuntimeError, match="handler failed"):
        pause.run(tmp_path)
    assert len(seen) == 1 and not seen[0].exists()
    assert original.read_bytes() == FIXTURE.encode()


def test_two_indistinguishable_client_and_application_traces(
    node26, tmp_path, monkeypatch
):
    pin(tmp_path, monkeypatch)
    monkeypatch.setenv("NODE_OPTIONS", "--invalid-node-option")
    result = pause.run(tmp_path)
    assert json.loads(json.dumps(result)) == pause.run(tmp_path / "src")
    assert result["source_sha256"] == pause.DIGEST
    assert result["clock"] == "virtual_ms"
    assert (result["delay_ms"], result["lookup_ms"]) == (210, 1)
    delivery, worker = result["cases"]
    assert [delivery["case"], worker["case"]] == ["delivery_delay", "worker_pause"]
    for case in (delivery, worker):
        assert case["client_elapsed_ms"] == {"frontend": 211, "checkoutservice": 212}
        assert case["handler_start_ms"] == {"frontend": 210, "checkoutservice": 211}
        assert case["application_logs"] == [
            {"at_ms": 210, "message": "Getting supported currencies..."},
            {"at_ms": 212, "message": "conversion request successful"},
        ]
    assert delivery["queue_arrival_ms"] == {"frontend": 210, "checkoutservice": 210}
    assert worker["queue_arrival_ms"] == {"frontend": 0, "checkoutservice": 0}
    assert delivery["independent_replay"] == {
        "sent_ms": 105,
        "logged_ms": 105,
        "elapsed_ms": 1,
    }
    assert worker["independent_replay"] == {
        "sent_ms": 105,
        "logged_ms": 212,
        "elapsed_ms": 108,
    }


@pytest.mark.parametrize(
    ("old", "new"),
    [
        ("function _carry", "function _missing"),
        ("./data/currency_conversion.json", "./other.json"),
        ("(n % 1) * 1e9", "0"),
        ("Getting supported currencies...", "unexpected message"),
        (
            "_getCurrencyData(data => {\n    const n",
            "logger.info('unexpected early log');\n  _getCurrencyData(data => {\n    const n",
        ),
        ("currency_code: to_code", "currency_code: 'wrong'"),
    ],
)
def test_handler_changes_break_the_experiment(node26, tmp_path, monkeypatch, old, new):
    assert FIXTURE.count(old) == 1
    pin(tmp_path, monkeypatch, FIXTURE.replace(old, new))
    with pytest.raises(RuntimeError, match="currency experiment failed"):
        pause.run(tmp_path)
