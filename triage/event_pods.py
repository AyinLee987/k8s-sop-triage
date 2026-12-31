"""Single-use evidence notice for the first complete pair of Kubernetes pages.

The caller supplies one ordered, untruncated delivery stream per investigation
and namespace. A name match never proves continuity of UID or log retention.
"""

from dataclasses import dataclass


@dataclass(frozen=True)
class Instance:
    name: str
    present: bool
    killed: bool
    uids: int
    success: int | None

    @property
    def absent(self):
        return not self.present and self.success is None


@dataclass(frozen=True)
class Snapshot:
    pods: int
    events: int
    names: tuple[Instance, ...]

    @property
    def issued(self):
        return max(self.pods, self.events)


class Join:
    """Observe successful unfiltered pages and successful log calls in order."""

    def __init__(self, namespace: str):
        if not namespace:
            raise ValueError("namespace required")
        self.namespace = namespace
        self.reset()

    def reset(self):
        self.closed = False
        self.last = 0
        self.pods = self.events = 0
        self.current = {}
        self.history = {}
        self.killed = set()
        self.success = {}

    def _check(self, rows, kind):
        for data in rows:
            meta = data.get("metadata") or {}
            if (
                data.get("kind") != kind
                or meta.get("namespace") != self.namespace
                or not meta.get("name")
            ):
                raise ValueError("invalid or out-of-scope page")

    def feed(self, n, command, rows=()):
        if self.closed or not command:
            return None
        if not isinstance(n, int) or n <= self.last:
            raise ValueError("delivery order")
        self.last = n
        if not rows and command in (["pods"], ["events"]):
            # An empty unfiltered delivery supersedes the preceding page.
            if command == ["pods"]:
                self.pods = 0
                self.current.clear()
                self.success.clear()
            else:
                self.events = 0
                self.history.clear()
                self.killed.clear()
            return None
        if command[0] == "logs":
            self.success[command[1]] = n
            return None
        if command == ["pods"] and rows:
            self._check(rows, "Pod")
            current = {r["metadata"]["name"]: r["metadata"].get("uid") for r in rows}
            if len(current) != len(rows):
                raise ValueError("duplicate name in table")
            self.current, self.pods = current, n
            self.success.clear()
        if command == ["events"] and rows:
            self._check(rows, "Event")
            self.history.clear()
            self.killed.clear()
            for r in rows:
                pod = r.get("involvedObject") or {}
                if (
                    pod.get("kind") != "Pod"
                    or pod.get("namespace") != self.namespace
                    or not pod.get("uid")
                    or not pod.get("name")
                ):
                    continue
                name = pod["name"]
                self.history.setdefault(name, set()).add(pod["uid"])
                if r.get("reason") == "Killing":
                    self.killed.add(name)
            self.events = n
        if not (self.events and self.pods):
            return None
        self.closed = True
        names = []
        for name, uids in self.history.items():
            observed = uids.copy()
            if self.current.get(name):
                observed.add(self.current[name])
            names.append(
                Instance(
                    name,
                    name in self.current,
                    name in self.killed,
                    len(observed),
                    self.success.get(name),
                )
            )
        return Snapshot(self.pods, self.events, tuple(names))
