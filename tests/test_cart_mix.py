"""One visible first page can conceal very different amounts of unrelated activity."""

import re

from test_cart_filter import lines
from test_log_funnel import page

from experiments.business import cart_mix as mix


def _render(api, original, order, args, eligible):
    expr = re.compile(args["filter"], re.IGNORECASE)
    admitted = [i for i in order if expr.search(original[i])]
    assert sorted(admitted) == sorted(eligible)
    shown = admitted[-args["limit"] :]
    params, text = page(
        total=len(original),
        matched=len(admitted),
        excluded=0,
        available=len(admitted),
        include=args["filter"],
        exclude=None,
        limit=args["limit"],
        window=False,
    )
    footer = text.split("\n", len(shown))[-1]
    return params, "\n".join([*[original[i] for i in shown], footer]), shown


def test_mixed_profiles_share_initial_response_and_change_only_later_selection(monkeypatch):
    monkeypatch.setattr(mix.f, "_wire", lambda rows, order: tuple(rows))
    monkeypatch.setattr(mix.retained, "_parse", lambda api, wire, pod: wire)
    monkeypatch.setattr(mix.retained, "_fields", lambda data: data)
    monkeypatch.setattr(mix.f, "_render_checked", _render)
    monkeypatch.setattr(mix, "_NOISE", (0, 52, 53, 54, 55, 60, 64))
    result = mix.experiment(None, lines(), len)
    assert result["same_initial_response"] == 28
    for sample in result["trials"]:
        s = sample["strategies"]
        n = sample["extra"]
        serial = sample["order"] == "serial"
        assert s["group"]["hits"] == s["individual"]["hits"] == 3
        assert s["group"]["lookups"] == 1 and s["individual"]["lookups"] == 3
        assert (s["events"]["hits"] == 3) == (n <= (53 if serial else 52))
        assert (s["error_or_500"]["hits"] == 3) == (
            sample["profile"] == "success" or n <= (54 if serial else 53)
        )
        if n >= 60:
            assert s["events"]["hits"] == 0


def test_target_ids_never_reused_for_extra_rows():
    original = mix.cost._longer_ids(lines())
    existing = {mix.holmes_io.parse_object(line)["http.req.id"] for line in original}
    for kind in ("success", "error"):
        extra = mix._suffix(original, kind, 64)
        ids = [mix.holmes_io.parse_object(line)["http.req.id"] for line in extra]
        assert len(set(ids)) == 64 and not set(ids).intersection(existing)
