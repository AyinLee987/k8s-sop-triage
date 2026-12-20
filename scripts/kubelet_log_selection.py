"""Exercise a pinned kubelet selector and the pinned Python log tool, with local storage.

Only the selector is compiled from Kubernetes. The status structs, runtime ID
parser, status lookup, successive snapshots and log contents are local fixtures.
The real Holmes parser, filtering, dispatcher and serializers process the reads.
"""

from __future__ import annotations

import argparse
import json
import os
import subprocess
from dataclasses import replace
from hashlib import sha256
from pathlib import Path
from tempfile import TemporaryDirectory

from scripts import cart_changing_logs as lab
from triage import log_preview
from triage.redecision import require

# kubernetes/kubernetes v1.33.0 pkg/kubelet/kubelet_pods.go
_HASH = "d51041d6fac54aa41b4e634cbe9b664f628bb2c93022f2516d797adb49a7815d"
_TYPES = """package fixture
import "errors"
type PodStatus struct {
    ContainerStatuses,InitContainerStatuses,EphemeralContainerStatuses []Status
}
type Status struct {
    Name,ContainerID string
    State,LastTerminationState State
}
type Terminated struct{ ContainerID string }
type Waiting struct{ Reason string }
type State struct {
    Running *struct{}
    Terminated *Terminated
    Waiting *Waiting
}
type ContainerID struct{ Value string }
func ParseContainerID(id string) ContainerID {return ContainerID{id}}
func GetContainerStatus(list []Status,name string)(Status,bool) {
    for _,s:=range list {if s.Name==name {return s,true}}
    return Status{},false
}
var ErrImagePull = errors.New("ErrImagePull")
var ErrImagePullBackOff = errors.New("ImagePullBackOff")
"""
_HOST = """package main
import (
    "encoding/json"
    "fmt"
    "os"
    v1 "selection.local/fixture"
    kubecontainer "selection.local/fixture"
    podutil "selection.local/fixture"
    images "selection.local/fixture"
)
type Kubelet struct{}
func main(){
    var inputs map[string][2]v1.Status
    if err:=json.NewDecoder(os.Stdin).Decode(&inputs); err!=nil {panic(err)}
    result:=map[string][2]string{}
    for label,pair:=range inputs{
        var selected [2]string
        for i,status:=range pair {
            p:=v1.PodStatus{ContainerStatuses:[]v1.Status{status}}
            id,err:=new(Kubelet).validateContainerLogStatus("frontend",&p,"server",i==1)
            if err==nil {selected[i]=id.Value}
        }
        result[label]=selected
    }
    if err:=json.NewEncoder(os.Stdout).Encode(result);err!=nil {panic(err)}
}
"""
A, B = "local://a", "local://b"
EXPECTED = {
    "waiting": [A, A],
    "empty_id": [A, A],
    "running": [B, A],
    "terminated": [B, A],
    "first_boot": [A, ""],
    "cross_restart": [A, A],
    "pending": ["", ""],
}


def snapshots():
    def state(current, ident="", last=""):
        active = (
            {"Waiting": {"Reason": "CrashLoopBackOff"}}
            if current == "waiting"
            else ({"Terminated": {"ContainerID": ident}} if current == "terminated" else {"Running": {}})
        )
        return {
            "Name": "server",
            "ContainerID": ident,
            "State": active,
            "LastTerminationState": {"Terminated": {"ContainerID": last}} if last else {},
        }

    rows = {
        "waiting": state("waiting", last=A),
        "empty_id": state("terminated", last=A),
        "running": state("running", B, A),
        "terminated": state("terminated", B, A),
        "first_boot": state("running", A),
        "pending": state("waiting"),
    }
    return {**{k: [v, v] for k, v in rows.items()}, "cross_restart": [rows["first_boot"], rows["running"]]}


def extract(raw):
    require(sha256(raw).hexdigest() == _HASH)
    start = b"func (kl *Kubelet) validateContainerLogStatus("
    end = b"\n}\n"
    require(raw.count(start) == 1)
    i = raw.index(start)
    return raw[i : raw.index(end, i) + len(end)]


def select(go, kubelet):
    method = extract(kubelet.read_bytes())
    env = {
        **os.environ,
        "GOTOOLCHAIN": "local",
        "GOWORK": "off",
        "GOPROXY": "off",
        "GOFLAGS": "",
        "CGO_ENABLED": "0",
    }
    with TemporaryDirectory(prefix="kubelet-log-select-") as d:
        work = Path(d)
        (work / "go.mod").write_bytes(b"module selection.local\n\ngo 1.22\n")
        (work / "fixture").mkdir()
        (work / "fixture" / "types.go").write_bytes(_TYPES.encode())
        (work / "main.go").write_bytes(_HOST.encode() + method)
        process = subprocess.run(
            [str(go), "run", "."],
            cwd=d,
            env=env,
            check=True,
            timeout=120,
            input=json.dumps(snapshots()).encode(),
            stdout=subprocess.PIPE,
        )
    result = json.loads(process.stdout)
    require(result == EXPECTED)
    return result


def read(source, ids, store, *, limit=2, **options):
    current, previous = ids
    require(current)
    ordered = store[current], store[previous] if previous else None
    spec = lab.Read(ordered[0], "", previous=ordered[1])
    run = lab.harness(source, spec, **options)
    out = run(replace(spec.case(), limit=limit))
    require(out.note and out.reads == 2 and out.note["current"] == "read")
    require(out.note["previous"] == ("read" if previous else "failed"))
    return out


def visible(out):
    body, footer = log_preview.split_output(out.call.result.data)
    require(footer)
    return [json.loads(v)["http.resp.status"] for v in body.splitlines()]


def run(source, go, kubelet):
    ids = select(go, kubelet)
    records = {A: "ab", B: "c"}
    original = read(source, ids["first_boot"], records)
    require(visible(original) == [500, 302] and original.note["recognized"] == 2)
    for mode in ("waiting", "empty_id", "cross_restart"):
        out = read(source, ids[mode], records)
        require(visible(out) == [302, 302] and out.note["recognized"] == 4)
        require(out.note["visible"] == 2 and out.note["state"] == "recoverable")
    for mode in ("running", "terminated"):
        other = read(source, ids[mode], records)
        require(other.note["recognized"] == 3 and visible(other) == [302, 302])
    # Static content collision is an adversarial storage control, not an estimate
    # of the likelihood of two different generations sharing an exact timestamp.
    same = read(source, ids["waiting"], {A: "a"})
    collision = read(source, ids["running"], {A: "a", B: "a"})
    within = read(source, ids["running"], {A: "", B: "aa"})
    for other in (collision, within):
        lab.lab._same(same, other)
        require(same.note == other.note and visible(other) == [500, 500])
    return {
        "selector_pairs": len(ids),
        "same_nonempty_id": sum(bool(x) and x == y for x, y in ids.values()),
        "holmes_calls": 9,
        "display_control": visible(original),
        "display_fallback": visible(out),
        "indistinguishable_inputs": 3,
    }


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    parser.add_argument("--source", type=Path, required=True)
    parser.add_argument("--kubelet", type=Path, required=True)
    parser.add_argument("--go", default="go")
    args = parser.parse_args()
    print(json.dumps(run(args.source, args.go, args.kubelet), sort_keys=True))
