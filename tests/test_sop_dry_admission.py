"""Reject invalid selections and avoid network clients for no-model dry runs."""

import pytest
from sop_dry_admission_replay import FREE, INVALID, PAID, RATES, _load, trial


@pytest.mark.parametrize("case", [*INVALID, *RATES])
def test_invalid_budgets_pricing_and_selection_never_create_clients(case):
    row = trial(case)
    assert row["rejected"] == 1 and not row["raised"]
    assert row["clients"] == row["calls"] == row["rule"] == row["model"] == 0


@pytest.mark.parametrize("case", FREE)
def test_zero_threshold_or_rule_without_api_key(case):
    row = trial(case)
    assert row["clients"] == row["calls"] == row["model"] == row["raised"] == 0
    assert row["rejected"] == int(case == "model_zero")
    assert row["rule"] == int(case != "model_zero")


@pytest.mark.parametrize("case", PAID)
def test_normal_selection_still_checks_model_tool_support(case):
    row = trial(case)
    assert row["clients"] == row["model"] == 1
    assert row["calls"] == (4 if case == "code" else 3)
    assert row["rule"] == int(case == "mixed") and not row["rejected"]


@pytest.mark.parametrize(
    "name,value",
    [
        ("BUDGET_MAX_MODEL_CALLS", "0"),
        ("BUDGET_MAX_MODEL_CALLS", "x"),
        ("BUDGET_MAX_TOOL_CALLS", "-1"),
        ("PRICE_OUTPUT_PER_M", "nan"),
        ("BUDGET_TOTAL_SECONDS", "inf"),
        ("BUDGET_PER_CALL_TIMEOUT", "-1"),
        ("LLM_API_KEY", " "),
    ],
)
def test_environment_checked_before_any_preflight(name, value, monkeypatch):
    target = _load()
    monkeypatch.setattr(target, "load_dotenv", lambda: None)
    monkeypatch.setattr(target, "load_scenarios", lambda **kw: [{"id": "R06"}])
    monkeypatch.setattr(target, "LLMClient", lambda: pytest.fail("unexpected model"))
    monkeypatch.setenv("LLM_API_KEY", "stub")
    monkeypatch.setenv(name, value)
    monkeypatch.setattr("sys.argv", ["offline", "--arms", "text", "--scenario", "R06"])
    if name == "LLM_API_KEY" or value == "0":
        assert target.main() == 1
    else:
        with pytest.raises(SystemExit) as ex:
            target.main()
        assert ex.value.code == 2
