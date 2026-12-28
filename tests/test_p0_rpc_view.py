import csv
import io
import json

import pytest

from scripts import p0_rpc_eval as evaluate
from scripts import p0_rpc_trial as trial
from scripts import p0_rpc_view as view


def examples():
    """Synthetic choices for testing presentation only."""
    data = view.inputs()
    init = {}
    paths = []
    labels = []
    targets = view.truth()
    for i, (obs, cards) in enumerate(data):
        r = {"keep": "H", "lead": "H", "action": "direct", "reason": "private"}
        init[i] = r
        for a, b in [
            ("direct", "callbacks"),
            ("callbacks", "direct"),
            ("peak", "direct"),
        ]:
            h = [trial.step(r, a, cards), trial.step(r, b, cards)]
            pulse = trial.final_packet(obs, trial.MENU, h, {**r, "action": "stop"})
            paths.append([i, pulse])
            labels.append([i, {"location": "none", "reason": "secret"}])
    lines = evaluate.locations(data, init, paths, labels)
    stream = io.StringIO()
    evaluate.publish([{**r, **targets[r["sample"]]} for r in lines], stream)
    return list(csv.DictReader(io.StringIO(stream.getvalue())))


def test_presentation():
    rows = examples()
    rows[0]["reason"] = "untrusted raw argument"
    page = view.content(rows)
    fragment = view.content(rows, fragment=True)
    assert "<!doctype" in page and "<!doctype" not in fragment and fragment in page
    assert "secret" not in page and "untrusted raw argument" not in page
    assert "%%REPLAY%%" not in page and "http:" not in page and "https:" not in page
    content = json.loads(
        fragment.split('id="rc-dataset">', 1)[1].split("</script>", 1)[0]
    )
    assert len(content) == 36 and all(d["free"] == "direct" for d in content)
    with pytest.raises(ValueError):
        view.replay(rows[1:])
    with pytest.raises(ValueError):
        view.replay(rows + rows)
    for bad in (
        {"actual": "other"},
        {"sample": "-1"},
        {"keep": "invalid"},
        {"predicted": "</script>"},
        {"first": "new"},
    ):
        with pytest.raises(ValueError):
            view.replay([{**rows[0], **bad}, *rows[1:]])
