"""Machine-readable scores cross redirected Windows streams without a shared locale."""

import io
import json
import sys

import pytest

from scripts import incident_archived, incident_recheck, redecision, redecision_score


@pytest.mark.parametrize("encoding", ["gbk", "ascii", "utf8", "cp1252"])
@pytest.mark.parametrize("job", [redecision_score, incident_recheck, incident_archived])
def test_isolated_cli_verdicts_survive_utf8_reader(monkeypatch, job, encoding):
    grades = {"pairs": [{"verdict": label} for label in ["通过", "部分", "错"]]}
    args = ["local", "private-folder", "--grades", "grades"]
    monkeypatch.setattr(redecision, "_read", lambda _: {})
    if job is redecision_score:
        args += ["--manifest", "receipts", "--out", "anonymous"]
        monkeypatch.setattr(job, "score", lambda *_: grades)
    else:
        args += ["--binding", "hash", "--marking", "anonymous"]
        monkeypatch.setattr(job, "collect", lambda *_: [])
        if job is incident_recheck:
            args += ["--reviews", "reviews", "--review-binding", "second"]
            monkeypatch.setattr(job, "mark", lambda *_: grades)
        else:
            monkeypatch.setattr(job, "compare", lambda *_: grades)
    monkeypatch.setattr(sys, "argv", args)
    with (
        io.BytesIO() as target,
        io.TextIOWrapper(
            target, encoding=encoding, newline="", write_through=True
        ) as stream,
    ):
        with monkeypatch.context() as patch:
            patch.setattr(sys, "stdout", stream)
            job.main()
        output = target.getvalue()
        assert output.isascii() and output.count(b"\n") == 1
        assert json.loads(output.decode("utf8")) == grades
        assert json.loads(output.decode(encoding)) == grades
