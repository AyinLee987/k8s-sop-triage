import pytest
from test_paired_cfs import HOST, POD, observe

from scripts import parent_visibility as pv

UID = "01234567-89ab-cdef-0123-456789abcdef"
GROUP = (
    "/kubepods.slice/kubepods-burstable.slice/kubepods-burstable-pod"
    + UID.replace("-", "_")
    + ".slice"
)


def inputs(side, labels=True, extra="", target=GROUP):
    pods, texts = observe("aligned", side)
    pods[0]["uid"] = UID
    lines = texts[HOST].replace("/kubepods/", GROUP + "/")
    tag = 'namespace="demo",pod="' + POD + '",' if labels else ""
    parent = "{" + tag + 'container="",id="' + target + '"}'
    add = "\n".join(
        f"{m}{parent} {v} {1735732800000 + side * 20000}"
        for m, v in [(pv.pm.PERIODS, 20 + side), (pv.pm.THROTTLED, 2), (pv.pm.USAGE, 4)]
    )
    return pods, lines + "\n" + add + extra


def page(side, named=True, **kw):
    return pv.scan("demo", *inputs(side, named, **kw))


@pytest.mark.parametrize("named,key", [(True, "both"), (False, "direct_only")])
def test_bind_direct_parent_only(named, key):
    a, b = page(0, named), page(1, named)
    assert pv.summary(a)["available"] == {key: 1}
    assert pv.summary(a, b)["available"] == {key: 1}
    assert pv.summary(a, a)["available"] == {"neither": 1}
    assert pv.summary(a, {})["available"] == {"neither": 1}


@pytest.mark.parametrize(
    "bad",
    [
        "conflict",
        "duplicate",
        "missing",
        "wrong_ts",
        "impossible",
        "reset",
        "moved",
        "swap",
    ],
)
def test_abstain_on_conflict_and_loss(bad):
    pods, lines = inputs(1)
    child, *parts = lines.rsplit("\n", 3)
    if bad == "conflict":
        parts[1] = parts[1].replace(POD, "unrelated")
    elif bad == "duplicate":
        parts.append(parts[0])
    elif bad == "missing":
        parts.pop(0)
    elif bad == "wrong_ts":
        parts[0] = parts[0][:-1] + "1"
    elif bad == "impossible":
        parts[1] = parts[1].replace(" 2 ", " 11 ")
    elif bad == "reset":
        parts[1] = parts[1].replace(" 2 ", " 1 ")
    elif bad == "moved":
        pods[0]["host"] = "10.9.8.7"
    else:
        pods[0]["instances"][0] = ("app", "containerd://" + "f" * 64, 1)
    b = pv.scan("demo", pods, "\n".join([child, *parts]))
    assert pv.summary(page(0), b)["available"] == {"neither": 1}


def test_qos_sibling_and_runtime_leaf_are_not_parents():
    for path in (
        GROUP + "/sandbox",
        GROUP.rsplit("/", 1)[0],
        GROUP[:-6] + "a.slice",
        GROUP + "/cri-containerd-" + 64 * "a" + ".scope",
    ):
        assert not pv.canonical(path, UID)
        assert pv.summary(page(0, target=path))["available"] == {"neither": 1}
    assert pv.canonical("/kubepods/burstable/pod" + UID, UID)


def test_other_metrics_never_replace_cfs():
    pods, text = inputs(1)
    state = pv.scan(
        "demo", pods, "\n".join(text.splitlines()[:-3] + [text.splitlines()[-1]])
    )
    assert "usage" in state[POD]["fields"]
    assert pv.summary(state)["available"] == {"neither": 1}


@pytest.mark.parametrize(
    "target,reason",
    [
        ("", "no_parent"),
        ("/unknown", "no_recognized_uuid"),
        ("/other/pod" + UID, "uid_other_format"),
        (GROUP.replace("01234567", "00000000"), "other_uuid"),
    ],
)
def test_separate_identity_from_directory_without_reclassifying(target, reason):
    pods, raw = inputs(0)
    page = pv.scan("demo", pods, raw.replace(GROUP, target))
    summary = pv.summary(page)
    fields = {"children_passed": 1, "stop_" + reason: 1}
    if reason == "uid_other_format":
        # The original acceptance rule checks only the final path component.
        fields["explicit_seen"] = 1
        assert summary["available"] == {"explicit_only": 1}
    else:
        assert summary["available"] == {"neither": 1}
    assert summary["fields"] == fields


def test_stop_before_path_when_child_id_does_not_match():
    pods, raw = inputs(0, False)
    page = pv.scan("demo", pods, raw.replace(f"{1:064x}", "a" * 64))
    assert pv.summary(page)["fields"] == {"stop_wrong_instance": 1}
