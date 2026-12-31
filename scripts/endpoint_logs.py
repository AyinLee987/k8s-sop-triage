"""R351. Inspect lines within each returned page. Never export log text, IDs or clocks."""

import re

from scripts import history_live_front as front
from scripts import relay_input as inp
from triage import log_pages, log_preview, trajectory
from triage.frontend_events import boutique_row
from triage.holmes_io import parse_object
from triage.log_time import NS, timestamp_ns
from triage.redecision import require as need


def owner(params):
    pod = params.get("pod_name", "")
    names = trajectory.services(pod)
    if (
        params.get("namespace") == "boutique"
        and len(names) == 1
        and re.fullmatch(re.escape(names[0]) + r"(?:-[a-z0-9]+)*", pod)
    ):
        return names[0]
    return None


def age(row, since, clock):
    when = timestamp_ns(row.get("timestamp"))
    if when is None:
        return "unknown"
    if when < since * NS:
        return "older"
    return "before" if when < clock * NS else "after"


# These name a call site, not an explicit target in the row. Never fold them
# into the strict target count. In particular, the catalog lookup made after
# ListRecommendations is distinct from calling the recommendation service.
WRAPPERS = {
    "failed to get shipping quote: ": "shippingservice",
    "could not retrieve cart: ": "cartservice",
    "failed to add to cart: ": "cartservice",
    "failed to complete the order: ": "checkoutservice",
}


def wrapper(row):
    match = front._signal(row)
    if match in ("catalog_error", "catalog_detail_warning"):
        return "productcatalogservice"
    if match in ("ad_refused", "ad_timeout", "ad_unavailable_other"):
        return "adservice"
    prefix, sep, rpc = str(row.get("error")).partition("rpc error: ")
    if (
        row.get("message") == "request error"
        and sep
        and front._RPC.fullmatch(sep + rpc)
    ):
        return WRAPPERS.get(prefix)
    return None


def signals(row, source):
    msg = row.get("message")
    if (
        source == "frontend"
        and msg == "request complete"
        and log_preview.latency(row) >= 0
    ):
        yield "latency", None, None
    if source == "uptime-checker" and msg == "synthetic check":
        endpoint = row.get("target")
        endpoint = endpoint if endpoint in inp.NAMES else None
        if row.get("status") == "ConnectionError":
            yield "connect", endpoint, None
        if type(row.get("took_ms")) in (int, float) and 0 <= row["took_ms"] <= 10**9:
            yield "latency", endpoint, None
    if (
        source == "frontend"
        and isinstance(msg, str)
        and msg.startswith("Failed to fetch the")
        and "connection refused" in msg
    ):
        yield "metadata_refused", None, None
    error = row.get("error")
    if source not in {"frontend", "promo-feed-sync"} or not isinstance(error, str):
        return
    if "connection refused" in error:
        kind = "refused"
    elif "deadline exceeded" in error or "i/o timeout" in error:
        kind = "timeout"
    else:
        return
    if (
        source == "frontend"
        and (msg in ("request error", front._AD, front._REC))
        and "rpc error: " in error
    ):
        yield kind, None, wrapper(row)
    if (
        source == "promo-feed-sync"
        and msg == "failed to upload snapshot to object storage"
    ):
        yield kind, None, None


def key(fragment, source, kind, target, via):
    """Test only the part of this row inside ONE excerpt. No joining the two edges."""

    def literal(name, value):
        return re.search(
            r'"' + re.escape(name) + r'"\s*:\s*"' + re.escape(value) + r'"', fragment
        )

    if target and not literal("target", target):
        return False
    if kind == "latency":
        field = "took_ms" if source == "uptime-checker" else "http.resp.took_ms"
        return bool(
            re.search(
                r'"' + re.escape(field) + r'"\s*:\s*\d+(?:\.\d+)?(?=\s*[,}])', fragment
            )
        )
    if kind == "connect":
        return bool(literal("status", "ConnectionError"))
    if kind == "metadata_refused":
        return "connection refused" in fragment and "Failed to fetch the" in fragment
    if via and not re.search(r'"error"\s*:\s*"[^"]*?rpc error: code = ', fragment):
        return False
    if kind == "refused":
        return "connection refused" in fragment
    return "deadline exceeded" in fragment or "i/o timeout" in fragment


def exposure(line, start, total, source, signal):
    if not key(line, source, *signal):
        return "masked"
    edge = inp.LIMIT // 2
    if total <= inp.LIMIT or start + len(line) <= edge or start >= total - edge:
        return "whole"
    left = line[: max(0, edge - start)]
    right = line[max(0, total - edge - start) :]
    if any(key(part, source, *signal) for part in (left, right)):
        return "key"
    return "trimmed"


def page(params, raw, clean, book, since, clock):
    source = owner(params)
    body, footer = log_preview.split_output(raw)
    need(source and footer and not log_preview.FOOTER.search(body))
    for title, name in (("Pod", "pod_name"), ("Namespace", "namespace")):
        need(
            [
                line
                for line in footer.splitlines()
                if line.startswith("- " + title + ":")
            ]
            == [f"- {title}: {params[name]}"]
        )
    [display] = [
        m for line in footer.splitlines() if (m := log_pages._DISPLAY.fullmatch(line))
    ]
    shown, available, omitted = (
        int(x.replace(",", ""))
        for x in (display[1] or display[2], display[3] or display[1], display[4] or "0")
    )
    lines = body.splitlines()
    need(len(lines) == shown and shown + omitted == available)
    multiple = bool(re.search(r"(?m)^- Container.*Multiple", footer))
    need(
        multiple
        or (
            log_pages._source(footer, params)
            and log_pages._counts(params, body, footer)
        )
    )
    hits = []
    offset = 0
    for original in lines:
        line = inp.clean(original, book)
        need(clean.startswith(line + "\n", offset))
        start = offset
        offset += len(line) + 1
        prefix = params["pod_name"] + "/server: "
        if multiple and not original.startswith(prefix):
            continue
        try:
            row = parse_object(original.removeprefix(prefix))
        except (ValueError, RecursionError):
            continue
        if source == "frontend" and not boutique_row(row, params["pod_name"]):
            continue
        for signal in signals(row, source):
            kind, target, via = signal
            hits.append(
                {
                    "kind": kind,
                    "target": target,
                    "via": via,
                    "age": age(row, since, clock),
                    "visible": exposure(line, start, len(clean), source, signal),
                }
            )
    return {
        "clipped": bool(omitted or log_preview.clipped(body)),
        "multiple": multiple,
        "rows": shown,
        "hits": hits,
    }
