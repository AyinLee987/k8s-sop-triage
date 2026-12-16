"""Resolve an explicitly named Boutique service without consulting any assessment."""

import re

from triage import trajectory
from triage.boutique import SERVICES

_SUBJECT = re.compile(
    r"(?P<head>[^()（）\r\n]+?)(?: *(?:\([^()（）\r\n]+\)|（[^()（）\r\n]+）))?",
    re.ASCII,
)
_INVENTORY = re.compile(
    r"(?:boutique/)?(?:(?:deployments?|service|statefulset|deployment\+pod|pod\+deployment|pod)/)?([a-z0-9-]+)",
    re.ASCII | re.IGNORECASE,
)


def resolution(obj, pods):
    """Associate by name only, not causal credit, ownership or intent."""
    if obj in SERVICES:
        return "literal"
    named = trajectory.services(obj)
    if len(named) != 1 or not (match := _SUBJECT.fullmatch(obj.strip())):
        return "unresolved"
    main = match["head"]
    subject = named[0]
    if (m := _INVENTORY.fullmatch(main)) and m[1] == subject:
        return "qualified"
    if (
        re.fullmatch(
            r"boutique/pod/" + re.escape(subject) + r"-[a-z0-9]{8,10}-[a-z0-9]{5}",
            main,
            re.ASCII | re.IGNORECASE,
        )
        and main.split("/")[-1] in pods
    ):
        return "queried_pod"
    return "unresolved"
