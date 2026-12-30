"""R318. Sample delays in a disposable copy using the R316 RPC interceptor."""

from __future__ import annotations

import json
from pathlib import Path
from random import Random

if __package__:
    from . import probe_timing_entry as base
else:
    import probe_timing_entry as base


class Fixture(base.Fixture):
    def __init__(self, path, delays=None):
        super().__init__(path)
        if delays is None:
            delays = json.loads(
                Path(__file__).with_name("delays.json").read_text("ascii")
            )
        self.delays = tuple(delays)
        self.case = None
        self.streams = {}

    def schedule(self, method, now):
        try:
            control = json.loads((self.path / "until").read_text("ascii"))
        except (FileNotFoundError, ValueError):
            return 0, 0
        if not isinstance(control, list) or len(control) != 2:
            return 0, 0
        end, case = control
        if (
            type(end) not in (int, float)
            or not now < end <= now + 2700
            or type(case) is not int
            or case not in (2, 3)
        ):
            return 0, 0
        with self.lock:
            if self.case is None:
                self.case = case
                seed = 20261231800 + 2 * case
                self.streams = {"business": Random(seed), "health": Random(seed + 1)}
            if self.case != case:
                return 0, 0
            self.seen[method] += 1
            return self.seen[method], self.streams[method].choice(self.delays)


if __name__ == "__main__":
    base.Fixture = Fixture
    base.main()
