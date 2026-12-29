"""Narrow R172 scope to the isolated dummy confirmation server."""

from __future__ import annotations

import re

from experiments.business import checkout_probe_client as client
from experiments.business import checkout_probe_pair as replica

WATCH = "ABTPXQLME"
ORDER = "-E-E-"
IMAGE = (
    "us-central1-docker.pkg.dev/google-samples/microservices-demo/emailservice:v0.10.3"
)
MODE = "starting the email service in dummy mode."
MESSAGE = "A request to send order confirmation email to "
RECEIPT = re.compile(
    re.escape(MESSAGE) + r"(lab-check-\d\d-\d\d)@example\.invalid has been received\."
)


def require(ok):
    if not ok:
        raise ValueError("invalid dummy mail sample")


def destination(ns, pod, all_pods, uid, side):
    require(side == "E")
    (server,) = pod["spec"]["containers"]
    require(server["image"] == IMAGE)
    return replica._verify_pod(ns, pod, tuple(all_pods), uid, side)


def verify(page, stage=None):
    require(type(page) is str and 0 < len(page) < 1_000_000 and page.count(MODE) == 1)
    require(stage is None or type(stage) is int and 0 <= stage <= len(ORDER))
    expected = (
        []
        if stage is None
        else [
            client.user(i, seq)
            for i in range(stage + 1)
            for seq in range(26 if i else 2)
        ]
    )
    require(page.count(MESSAGE) == len(expected) and RECEIPT.findall(page) == expected)
    return {"dummy": True, "received": len(expected)}
