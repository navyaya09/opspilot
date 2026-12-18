"""Runbook retrieval on real evidence.

Regression test for the Phase 3 weak spot: in the app-errors end-to-end test, BM25 ranked
database-unavailable.md first (54.0 vs 33.0). Routine Kubernetes events (probe failures while a
pod started, "Container started" repeated) and HTTP verbs outvoted the actual signals
("unhandled error", RuntimeError, HTTP 500). The fixtures are the evidence from that run.
"""

import json
from pathlib import Path

import pytest

from app.graph import retrieval_query, retrieve_runbooks
from app.rag import RunbookIndex
from tests.conftest import RUNBOOKS

FIXTURES = Path(__file__).resolve().parent / "fixtures"


def load(name: str) -> dict:
    return json.loads((FIXTURES / name).read_text())


class _Deps:
    runbooks = RunbookIndex.from_directory(RUNBOOKS)


@pytest.mark.parametrize(
    ("fixture", "expected"),
    [
        ("phase3_app_errors.json", "app-errors.md"),
        ("phase3_database_down.json", "database-unavailable.md"),
    ],
)
def test_real_evidence_ranks_the_right_runbook_first(fixture, expected):
    hits = retrieve_runbooks(load(fixture), _Deps)["runbooks"]
    assert hits[0]["name"] == expected
    # ... and by a clear margin, not a coin flip
    assert hits[0]["score"] >= 1.5 * hits[1]["score"]


def test_app_errors_case_is_not_steered_by_old_startup_events():
    state = load("phase3_app_errors.json")
    events_text = " ".join(text for text, _ in retrieval_query(state)[4:])
    # The probe failures happened ~4 minutes before the alert, while pods were starting up.
    assert "connection refused" not in events_text


def test_repeated_terms_count_once():
    index = RunbookIndex.from_directory(RUNBOOKS)
    once = index.search("Container started")
    many = index.search("Container started " * 20)
    assert [(rb.name, round(s, 6)) for rb, s in once] == [(rb.name, round(s, 6)) for rb, s in many]


def test_normal_events_are_ignored():
    state = load("phase3_app_errors.json")
    noisy = json.loads(json.dumps(state))
    noisy["k8s"]["events"] += [
        {"type": "Normal", "reason": "Pulled", "object": "pod/orders-x", "message": 'Container image "postgres:16-alpine" already present',
         "count": 9, "last_seen": state["starts_at"]},
    ] * 10
    assert retrieve_runbooks(noisy, _Deps)["runbooks"] == retrieve_runbooks(state, _Deps)["runbooks"]
