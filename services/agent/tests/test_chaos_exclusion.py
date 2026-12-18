"""The agent must diagnose from symptoms only: fault-injection data never reaches its evidence."""

import json

import pytest

from app.graph import build_graph
from app.prometheus import evidence_queries
from app.sanitize import check_query, clean_labels, clean_log_line, scrub_text
from tests.conftest import ALERT


def test_queries_referencing_chaos_metrics_are_refused():
    with pytest.raises(ValueError):
        check_query("max by (fault) (chaos_fault_active)")


def test_no_evidence_query_mentions_chaos():
    for promql, _, _ in evidence_queries("opspilot", "orders").values():
        assert "chaos" not in promql.lower()
        check_query(promql)


def test_prometheus_client_drops_chaos_series(prometheus):
    from datetime import datetime, timedelta, timezone

    end = datetime.now(timezone.utc)
    series = prometheus.query_range("up", end - timedelta(minutes=5), end, 30)
    assert series  # the normal series survives
    assert all("chaos" not in json.dumps(s["metric"]) for s in series)


def test_log_filter():
    assert clean_log_line(json.dumps({"msg": "chaos config updated", "chaos": {"db_down": True}})) is None
    assert clean_log_line(json.dumps({"msg": "chaos reset"})) is None
    assert clean_log_line(json.dumps({"msg": "request", "path": "/admin/chaos", "status": 200})) is None
    assert clean_log_line("chaos: plain text") is None

    request = clean_log_line(json.dumps({"msg": "request", "path": "/products", "status": 500, "chaos": ["errors"]}))
    assert request == {"msg": "request", "path": "/products", "status": 500}  # kept, marker stripped

    assert clean_log_line(json.dumps({"msg": "unhandled error", "error": "RuntimeError"}))["error"] == "RuntimeError"


def test_labels_and_prompt_scrub():
    assert clean_labels({"alertname": "X", "chaos_fault": "errors"}) == {"alertname": "X"}
    assert scrub_text("keep this\nchaos_fault_active 1\nand this") == "keep this\nand this"


def test_full_investigation_never_shows_chaos_data_to_the_llm(make_deps, prom_server):
    """End to end: Prometheus, logs and events all serve chaos data; none of it may reach the LLM."""
    deps = make_deps()
    result = build_graph(deps).invoke({"alert": ALERT, "incident_id": 1})

    # Prometheus was never asked for chaos metrics.
    assert prom_server.queries
    assert all("chaos" not in q["query"].lower() for q in prom_server.queries)

    # Nothing chaos-related in any piece of evidence or in the prompt.
    for part in ("metrics", "logs", "k8s", "runbooks", "labels", "annotations"):
        assert "chaos" not in json.dumps(result[part]).lower(), part
    system, prompt = deps.llm.calls[0]
    assert "chaos" not in (system + prompt).lower()

    # ...while the real symptoms are still there.
    assert "unhandled error" in prompt
    assert "500" in prompt
