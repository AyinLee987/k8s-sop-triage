from scripts import cap_shortcut_result as m


def test_locked_labels_and_counts():
    data = m.verified()
    readings = data["result"]
    assert len(data["cpu_truth"]) == 18 and set(data["cpu_truth"]) == set(
        m.s.verified()
    )
    assert not any(k.startswith("FT") for k in data["cpu_truth"])
    assert readings["passed"]
    assert (
        readings["validation"]["cpu"]["n"] == 3
        and readings["validation"]["no_cpu"]["n"] == 4
    )
    assert len(readings["reused"]) == 5 and len(readings["novel"]) == 2
    assert readings["templates"]["scored"]["methods"]["threshold"]["exact"] == 10
    assert data["checked_server_count"] == 179
    assert not (data["lower_non_cpu"] or data["higher_cpu"] or data["unknown_targets"])


def test_opposite_examples_break_configuration_only_predictions():
    original = m.s.verified()
    truth = m.targets(original.keys())
    for k in m.s.EXTRA:
        if not truth[k]:
            continue
        current = original[k]["active"]
        [actual] = truth[k]
        current[actual]["server"] = 100
        replacement = next(
            n for n, r in current.items() if "server" in r and n != actual
        )
        current[replacement]["server"] = 25
        original[k].update(m.s.predict(current, m.h.get(m.s.DOC)["base"]))
        report = m.audit(original, truth)
        assert not report["result"]["passed"]
        assert report["lower_non_cpu"] == [[k, replacement, 25]]
        assert report["higher_cpu"] == [[k, actual, 100]]
        break
    else:
        raise AssertionError("expected a CPU-positive example")
