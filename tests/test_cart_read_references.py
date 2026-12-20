"""Only cite displayed body positions, never the ordinal in the original input."""

from concurrent.futures import ThreadPoolExecutor
from itertools import product
from types import SimpleNamespace

import pytest
from test_cart_read_pair import _closed, _first, _history, _invoke
from test_cart_write_repair import ARGS, BASE

from scripts import cart_read_references as audit
from triage import cart_read_pair as pair


def _page(labels, shown, first=None, *, cite=True):
    logs = [SimpleNamespace(content=s, timestamp_ms=BASE + 550) for s in labels]
    targets = {i for i, s in enumerate(labels) if s != "n"}
    return pair._Page(b"local", logs, ARGS, targets, shown, first, cite=cite)


def _mapping(first, second):
    return pair._coverage(first, second, cite=True).get("references")


def test_ordinal_includes_only_displayed_lines_but_all_visible_noise():
    first = _page("axnb", [2, 3])
    second = _page("xnanb", [1, 2, 3, 4], first)
    assert _mapping(first, second) == {"first": [2], "second": [2]}
    assert "references" not in pair._coverage(first, second)
    assert _page("a", [0], cite=False).positions is None


def test_do_not_pick_one_of_two_copies_even_when_another_match_is_unique():
    first = _page("aab", [0])
    second = _page("aab", [0, 1, 2], first)
    assert _mapping(first, second) is None
    assert pair._coverage(first, second)["gained"] == 2


def test_all_small_multiplicities():
    for total, after in product(range(5), repeat=2):
        for initial, visible in product(range(total + 1), range(after + 1)):
            a = _page("a" * total, range(initial))
            b = _page("a" * after, range(visible), a)
            new = max(0, min(total, visible) - initial)
            refs = _mapping(a, b)
            if not initial + new or 0 < new < visible:
                assert refs is None
            else:
                assert refs == {"first": list(range(1, initial + 1)), "second": list(range(1, new + 1))}


@pytest.mark.parametrize("items,body,ok", [(1, 120, True), (1, 121, False), (12, 12, True), (13, 13, False)])
def test_map_limits(items, body, ok):
    a = _page("a" * items, [])
    b = _page("n" * (body - items) + "a" * items, range(body), a)
    assert bool(_mapping(a, b)) is ok


def _suffix(flag, n=1024):
    with pair.Followup(cite=flag) as owner:
        h = _history()
        _first(owner, h)
        b = _invoke(owner, h, 2)
        out = owner.input(h, b.call, b.receipt, compacted=False, max_added_bytes=n)
        _closed(owner)
        return out[-1]["content"][len(h[-1]["content"]) :]


def test_whole_map_or_only_counts():
    plain, full = _suffix(False), _suffix(True)
    assert _suffix(1) == plain and "正文第" not in plain and "补查正文第 1 行" in full
    assert _suffix(True, len(full.encode())) == full
    assert _suffix(True, len(full.encode()) - 1) == plain
    assert _suffix(True, len(plain.encode()) - 1) == ""
    assert _suffix(True, len(plain.encode())) == plain


def test_second_call_cannot_reuse_reference_after_tampering():
    with pair.Followup(cite=True) as owner:
        h = _history()
        _first(owner, h)
        b = _invoke(owner, h, 2)
        h[-1]["content"] += "!"
        assert owner.input(h, b.call, b.receipt, compacted=False) is h
        _closed(owner)


def test_independent_maps_on_two_threads():
    def run(order):
        a = _page("a", [])
        b = _page(order, range(len(order)), a)
        return _mapping(a, b)["second"]

    with ThreadPoolExecutor(max_workers=2) as pool:
        assert list(pool.map(run, ["ab", "ba"] * 8)) == [[1], [2]] * 8


def test_all_prelabelled_maps_match_displayed_targets():
    labels = list(audit.cases())
    assert len(labels) == 34 and len({k for k, _, _ in labels}) == 34
    for _, case, refs in labels:
        if refs is None:
            continue
        bodies = [
            "\n".join(audit.lab.line(c)[1] for c in spec.displayed) for spec in (case.first, case.second)
        ]
        first, second = refs
        counts = audit.distribution(bodies, {"first": first, "second": second})
        assert counts.total() == len(first) + len(second)
        assert len(second) == case.gap[0]


@pytest.mark.parametrize("index", [1, 2])
@pytest.mark.parametrize(
    "text,allowed",
    [
        ("  tool_call_metadata={}\nordinary", False),
        ("Params used for the tool call: {}\nordinary", False),
        ("ordinary\ntool_call_metadata={}", True),
    ],
)
def test_ambiguous_header_on_either_page(index, text, allowed):
    with pair.Followup(cite=True) as owner:
        h = _history()
        for i in (1, 2):
            item = _invoke(owner, h, i, body=text if index == i else None)
            info = owner.accept(h, item.call, item.receipt, compacted=False)
        assert info["gained"] == 1
        assert ("references" in info) is allowed


def test_recheck_the_copy_that_goes_to_the_model(monkeypatch):
    original = pair.deepcopy
    with pair.Followup(cite=True) as owner:
        h = _history()
        _first(owner, h)
        b = _invoke(owner, h, 2)

        def insert(history):
            history[2]["content"] = "noise\n" + history[2]["content"]
            return original(history)

        monkeypatch.setattr(pair, "deepcopy", insert)
        assert owner.input(h, b.call, b.receipt, compacted=False) is h
        _closed(owner)
