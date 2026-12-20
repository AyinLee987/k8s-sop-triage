"""Only active Pod owner identities and named application CPU can qualify a trial."""

import json
from copy import deepcopy

import pytest
from test_cpu_sweep import Lab

from triage.cpu_sample import sample, verify_window
from triage.cpu_sweep import Calibration, SweepError
from triage.kube import KubeResult


def meta(uid, owner, kind):
    return {
        "uid": uid,
        "namespace": "boutique",
        "labels": {"app": "cartservice"},
        "ownerReferences": [{"controller": True, "kind": kind, "uid": owner}],
    }


class Cluster(Lab):
    def __init__(self):
        super().__init__()
        self.rs = {
            "kind": "ReplicaSet",
            "metadata": meta("rs", "demo-cart", "Deployment"),
            "spec": {"replicas": 1},
        }
        self.pod = {
            "kind": "Pod",
            "metadata": meta("pod", "rs", "ReplicaSet"),
            "spec": deepcopy(self.state.obj["spec"]["template"]["spec"]),
            "status": {
                "conditions": [{"type": "Ready", "status": "True"}],
                "phase": "Running",
                "containerStatuses": [
                    {"name": "log-shipper", "ready": True, "restartCount": 3},
                    {
                        "name": "server",
                        "ready": True,
                        "restartCount": 0,
                        "containerID": "private-id",
                        "state": {"running": {"startedAt": "2026-12-20T00:00:00Z"}},
                    },
                ],
            },
        }
        self.old = deepcopy(self.pod)
        self.old["metadata"].update(uid="old", deletionTimestamp="past")
        self.old["metadata"]["ownerReferences"][0]["uid"] = "other"
        self.pages = {"pods": [self.old, self.pod], "replicasets": [self.rs]}

    def handle(self, args):
        if args[2] == "get" and args[3] in self.pages:
            assert args == ["-n", "boutique", "get", args[3], "-l", "app=cartservice", "-o", "json"]
            return KubeResult(True, json.dumps({"items": self.pages[args[3]]}))
        return super().handle(args)


@pytest.mark.parametrize("spec_first", [False, True])
@pytest.mark.parametrize("status_first", [False, True])
def test_counter_belongs_to_the_named_container_in_any_order(spec_first, status_first):
    lab = Cluster()
    cs = lab.pod["spec"]["containers"]
    status = lab.pod["status"]["containerStatuses"]
    app = status[1]
    if spec_first:
        cs.reverse()
    if status_first:
        status.reverse()
    with Calibration(lab.runner, "cartservice") as trial:
        start = sample(trial)
        assert start.eligible()
        app.update(ready=False, restartCount=3)
        after = sample(trial)
        assert not verify_window(start, after)
        assert after.describe() == "pod=True app=False restarts=3"
        assert "private" not in after.describe()


def test_pod_can_be_unavailable_even_with_a_ready_process():
    lab = Cluster()
    lab.pod["status"]["conditions"][0]["status"] = "False"
    assert not sample(Calibration(lab.runner, "cartservice")).eligible()


@pytest.mark.parametrize(
    "problem",
    [
        "replicas",
        "controller",
        "duplicate",
        "missing",
        "negative",
        "boolean",
        "unknown",
        "cpu",
        "mixed",
        "missing_main",
        "incomplete",
    ],
)
def test_inconclusive_windows_never_qualify(problem):
    lab = Cluster()
    statuses = lab.pod["status"]["containerStatuses"]
    if problem == "replicas":
        lab.rs["spec"]["replicas"] = 2
    elif problem == "controller":
        lab.pod["metadata"]["ownerReferences"][0]["uid"] = "other"
    elif problem == "duplicate":
        statuses.append(deepcopy(statuses[1]))
    elif problem == "missing":
        statuses.pop()
    elif problem == "negative":
        statuses[1]["restartCount"] = -1
    elif problem == "boolean":
        statuses[1]["restartCount"] = False
    elif problem == "unknown":
        lab.pod["status"]["conditions"][0]["status"] = "Unknown"
    elif problem == "cpu":
        lab.pod["spec"]["containers"][1]["resources"]["limits"]["cpu"] = "10m"
    elif problem == "mixed":
        lab.pages["replicasets"].append(deepcopy(lab.rs))
    elif problem == "missing_main":
        lab.pod["spec"]["containers"].pop()
    elif problem == "incomplete":
        lab.pages["pods"].pop()
    with pytest.raises(SweepError):
        sample(Calibration(lab.runner, "cartservice"))


def test_same_name_and_settings_do_not_bind_across_replaced_instances():
    lab = Cluster()
    trial = Calibration(lab.runner, "cartservice")
    start = sample(trial)
    lab.pod["metadata"]["uid"] = "new"
    with pytest.raises(SweepError, match="changed"):
        verify_window(start, sample(trial))


@pytest.mark.parametrize("what", ["containerID", "startedAt"])
def test_business_restart_count_may_reset_inside_one_pod(what):
    lab = Cluster()
    trial = Calibration(lab.runner, "cartservice")
    before = sample(trial)
    side, app = lab.pod["status"]["containerStatuses"]
    side["containerID"] = "other-helper"
    assert verify_window(before, sample(trial))
    if what == "containerID":
        app["containerID"] = "other-business"
    else:
        app["state"]["running"]["startedAt"] = "2026-12-20T01:00:00Z"
    assert "private-id" not in repr(before) + before.describe()
    with pytest.raises(SweepError, match="business container changed"):
        verify_window(before, sample(trial))
    app.pop("containerID")
    app.pop("state")
    with pytest.raises(SweepError, match="missing running"):
        sample(trial)
