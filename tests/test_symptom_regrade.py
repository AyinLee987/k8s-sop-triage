"""An identical edit reuses one grade only on the same original and reading."""

from scripts import symptom_regrade as g


def test_design():
    plans = {
        "h": {"A": [2], "B": [2], "C": []},
        "n": {"B": [2], "C": []},
    }
    old = {(s, (), r): True for s in ("h", "n") for r in (1, 2)}
    old["n", (2,), 1] = True
    jobs = g.design(plans, old)
    assert sorted(jobs.values()) == [["h", [2], 1], ["h", [2], 2], ["n", [2], 2]]
    assert jobs == g.design(dict(reversed(plans.items())), old)


def test_history():
    cases, marks, _ = g.archive()
    assert len(cases) == 42 and len(marks) == 108
    assert all((s, (), rep) in marks for s in cases for rep in (1, 2))
    assert all(("N002", (3,), rep) in marks for rep in (1, 2))
    assert ("N003", (3,), 1) not in marks
    assert all(v["success"] is False for (s, _, _), v in marks.items() if s == "N002")


def test_receipt_uses_archived_installation_only(monkeypatch, tmp_path):
    cli = "D:/xx/OpenAI.Codex_26.1218.14179.0_x64/pkg/codex.exe"
    monkeypatch.setattr(
        g.h, "arguments", lambda d, m, reader: [cli, "exec", m, str(d), reader]
    )
    assert g.old_command(tmp_path) == [
        cli.replace(".14179.", ".6710."),
        "exec",
        g.h.EDITOR,
        str(tmp_path),
        False,
    ]
