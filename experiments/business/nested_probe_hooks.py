"""Test-only event marker and receipt adapter. Embedded in the disposable pod."""

import logging
import runpy
import time

EVENT = "local-list-record"
LOG = "recommendationservice-server"


def install_marker(waits):
    from opentelemetry import trace

    script = iter(waits)

    def mark(record):
        if record.name == LOG and record.getMessage().startswith(
            "[Recv ListRecommendations] product_ids="
        ):
            pause = next(script)
            span = trace.get_current_span()
            started = time.time_ns()
            t0 = time.perf_counter_ns()
            if pause:
                time.sleep(pause / 1000)
            actual = time.perf_counter_ns() - t0
            ended = time.time_ns()
            span.add_event(
                EVENT,
                attributes={"start_ns": started, "actual_ns": actual},
                timestamp=ended,
            )
        return True

    logging.getLogger(LOG).addFilter(mark)
    runpy.run_path("recommendation_server.py", run_name="__main__")


def complete(row, linked_check):
    marks = row.get("marks", [])
    if len(marks) != 1 or not linked_check(row):
        return False
    mark = marks[0]
    server, client = sorted(row["spans"], key=lambda z: z["kind"])
    return (
        mark["id"] == server["id"]
        and client["end"] <= mark["start"] <= mark["end"] <= server["end"]
        and 0 <= mark["sleep"] <= row["elapsed"]
        and abs(mark["end"] - mark["start"] - mark["sleep"]) <= 1_000_000
    )


def quiet(row, linked_check):
    return (
        complete(row, linked_check)
        and 0 < row["elapsed"] <= 30_000_000
        and row["catalog"][0]["sleep"] <= 30_000_000
        and row["gateway"][0]["sleep"] <= 30_000_000
        and all(0 < s["end"] - s["start"] <= 30_000_000 for s in row["spans"])
    )


def with_marks(base, linked_check):
    class MarkedFixture(base):
        def collect(self, request, context):
            # Register the matching current server span before waking the gate.
            with self.guard:
                for resource in request.resource_spans:
                    for scope in resource.scope_spans:
                        for span in scope.spans:
                            i = self.ids.get(span.trace_id.hex())
                            if i is None:
                                continue
                            for event in span.events:
                                if event.name != EVENT:
                                    continue
                                v = {a.key: a.value.int_value for a in event.attributes}
                                self.rows[i].setdefault("marks", []).append(
                                    {
                                        "id": self.label(span.span_id.hex()),
                                        "start": v.get("start_ns", 0) - self.epoch,
                                        "end": event.time_unix_nano - self.epoch,
                                        "sleep": v.get("actual_ns", -1),
                                    }
                                )
            return super().collect(request, context)

        def run(self, client, inside, outside):
            super().run(client, inside, outside)
            if len(self.rows) > 2:
                return
            # Both pods have an exported warm-up followed by an independent
            # zero-wait comparison. Stop before the first delayed request on failure.
            limit = time.monotonic() + 20
            while time.monotonic() < limit:
                with self.guard:
                    row = self.rows[-1]
                    if len(row["spans"]) >= 2:
                        if (
                            complete(row, linked_check)
                            if row["i"] == 0
                            else quiet(row, linked_check)
                        ):
                            return
                        break
                time.sleep(0.2)
            raise ValueError("control failed")

    return MarkedFixture
