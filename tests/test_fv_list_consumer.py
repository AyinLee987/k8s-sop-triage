import json

import pytest

from scripts import fv_list_consumer as consumer
from scripts.fv_handoff import GRADE, NOTE


def example():
    item = {"object": "demo", "cause": "frontend limits operating"}
    report = {
        "root_causes": [item],
        NOTE: [{"cause": "the old database notes"}],
        "explanation": "frontend limits operating",
    }
    return "full prose\n" + "```json\n" + json.dumps(report) + "\n```"


def test_list_excludes_explanation_prose_and_notes_but_preserves_items():
    sample = example()
    masked = consumer.render(sample, "list")
    _, block, _ = consumer.review.unpack(masked)
    assert set(block) == {"root_causes"}
    assert "full prose" not in masked and "database" not in masked
    assert consumer.review.unpack(sample)[1]["root_causes"] == block["root_causes"]
    assert consumer.review.unpack(consumer.reference(masked))[1][NOTE] == []
    assert consumer.render(sample, "full") == sample
    with pytest.raises(ValueError):
        consumer.render(sample, "all")


def test_nonunique_source_is_retained_and_hidden_quote_not_counted():
    raw = example()
    assert consumer.fields(raw, "frontend limits") == ["explanation", "roots.1.cause"]
    assert consumer.fields(raw, "database notes") == ["notes.1.cause"]
    assert consumer.fields(raw, "full prose") == ["prose"]
    assert consumer.fields(consumer.render(raw, "list"), "database notes") == []
    assert consumer.fields(raw, "demo") == []


def test_old_grading_schema_is_not_changed():
    assert "mechanism_quote" not in GRADE["properties"]["causes"]["items"]["required"]
    assert (
        "mechanism_quote" in consumer.SHAPE["properties"]["causes"]["items"]["required"]
    )


def test_mechanism_must_quote_visible_text():
    packet = {"object": {"name": "demo"}, "decidable": True, "mechanism": "cpu"}
    claim = {
        "target": "demo",
        "position": "对",
        "mechanism": "对",
        "source": "清单",
        "item": 1,
        "quote": "frontend limits",
        "mechanism_quote": "frontend limits operating",
    }
    result = {"causes": [claim], "extras": [], "conflict": False}
    masked = consumer.render(example(), "list")
    assert consumer.score(masked, packet, result)["overall"]["passed"]
    claim["mechanism_quote"] = "database notes"
    assert consumer.score(masked, packet, result)["overall"]["passed"] is None


def test_export_omits_private_material_and_rejects_missing_repeats():
    import io

    config = {"groups": [["who", "original", "full", "key"]]}
    target = {
        "position": "对",
        "mechanism": "对",
        "verified": True,
        "position_fields": ["prose"],
        "mechanism_fields": ["notes.1.cause"],
        "quote": "private excerpt",
    }
    scores = {
        "targets": [target, target],
        "overall": {"extra": 0, "conflict": False, "passed": True},
    }
    rows = [{"rep": i, "key": "key", "score": scores} for i in (1, 2)]
    out = io.StringIO()
    consumer.publish(config, rows, out)
    assert len(out.getvalue().splitlines()) == 3
    assert "private" not in out.getvalue()
    for invalid in (rows[:1], rows + rows):
        with pytest.raises(ValueError):
            consumer.publish(config, invalid, out)
