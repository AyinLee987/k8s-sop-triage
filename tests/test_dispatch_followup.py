from scripts import dispatch_followup as f


def test_reconnected_record_and_explicit_demotion():
    dev = f.development()
    assert len(dev) == 19 and ("H04", 1, "A") not in dev
    assert dev["FV07", 2, "B"]["missing"] == [1]
    assert dev["FV03", 1, "A"]["expected"] == [1]
    assert dev["FV03", 1, "A"]["missing"] == []
    assert dev["H03", 2, "B"]["changes"][0]["kind"] == "demoted"
    assert dev["H02", 2, "B"]["changes"][0]["kind"] == "replaced"


def test_inventory():
    data = f.verified()
    rows = f.originals(f.d.verified(), data)
    assert len(data["first"]) == 22
    assert len(rows) * 2 == len(data["jobs"])
    assert data["seal"]["model"] == f.h.EXECUTOR
