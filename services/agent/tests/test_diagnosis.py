import json

import pytest

from app.diagnosis import DiagnosisParseError, extract_json, parse_diagnosis

VALID = {
    "root_cause_category": "database_unavailable",
    "summary": "The app cannot reach Postgres.",
    "confidence": 0.9,
    "evidence": ["503s", "connection refused"],
    "suggested_fix": "Restore Postgres.",
    "runbook_used": "database-unavailable.md",
}


def test_plain_json():
    d = parse_diagnosis(json.dumps(VALID))
    assert d.root_cause_category == "database_unavailable"
    assert d.confidence == 0.9
    assert d.runbook_used == "database-unavailable.md"


def test_code_fenced_json():
    assert parse_diagnosis(f"```json\n{json.dumps(VALID)}\n```").confidence == 0.9


def test_json_surrounded_by_prose():
    text = f"Here is my analysis:\n{json.dumps(VALID)}\nHope this helps!"
    assert parse_diagnosis(text).root_cause_category == "database_unavailable"


@pytest.mark.parametrize(
    ("raw", "expected"),
    [("Database Unavailable", "database_unavailable"), ("oom-crash-loop", "oom_crash_loop"), ("network", "unknown"), (None, "unknown")],
)
def test_category_is_normalised(raw, expected):
    assert parse_diagnosis(json.dumps(VALID | {"root_cause_category": raw})).root_cause_category == expected


@pytest.mark.parametrize(("raw", "expected"), [(1.7, 1.0), (-0.2, 0.0), ("85%", 0.85), (85, 0.85), ("high", 0.0), (None, 0.0)])
def test_confidence_is_clamped_to_0_1(raw, expected):
    assert parse_diagnosis(json.dumps(VALID | {"confidence": raw})).confidence == expected


def test_evidence_string_becomes_a_list_and_null_runbook_is_none():
    d = parse_diagnosis(json.dumps(VALID | {"evidence": "one item", "runbook_used": "null"}))
    assert d.evidence == ["one item"]
    assert d.runbook_used is None


def test_missing_fields_get_defaults():
    d = parse_diagnosis('{"root_cause_category": "app_errors"}')
    assert d.confidence == 0.0 and d.evidence == [] and d.summary == ""


@pytest.mark.parametrize("text", ["no json here", "{not: valid json}", "[1, 2, 3]", ""])
def test_unusable_replies_raise(text):
    with pytest.raises(DiagnosisParseError):
        parse_diagnosis(text)


def test_extract_json_returns_an_object():
    assert extract_json('{"a": 1}') == {"a": 1}
