from datetime import datetime

from app.graph import build_graph, parse_time, target_from_labels
from tests.conftest import ALERT, NOW, diagnosis_json

FIRST_PASS = ["parse_alert", "gather_metrics", "gather_logs", "gather_k8s", "retrieve_runbooks", "diagnose"]
SECOND_PASS = ["widen_window", "gather_metrics", "gather_logs", "gather_k8s", "retrieve_runbooks", "diagnose"]


def run(deps):
    return build_graph(deps).invoke({"alert": ALERT, "incident_id": 7})


def query_windows_minutes(prom_server) -> set[int]:
    return {round((float(q["end"]) - float(q["start"])) / 60) for q in prom_server.queries}


def test_confident_diagnosis_goes_straight_to_report(make_deps, prom_server):
    deps = make_deps([diagnosis_json("app_errors", 0.9)])
    result = run(deps)

    assert result["trace"] == FIRST_PASS + ["report"]
    assert result["attempts"] == 1
    assert result["diagnosis"]["root_cause_category"] == "app_errors"
    assert len(deps.llm.calls) == 1
    assert len(deps.reporter.states) == 1
    assert deps.reporter.states[0]["incident_id"] == 7
    # evidence window: 15 minutes before the alert (which started 3 minutes ago) until now
    assert query_windows_minutes(prom_server) == {18}


def test_low_confidence_loops_back_once_with_a_wider_window(make_deps, prom_server):
    deps = make_deps([diagnosis_json("unknown", 0.3), diagnosis_json("database_unavailable", 0.85)])
    result = run(deps)

    assert result["trace"] == FIRST_PASS + SECOND_PASS + ["report"]
    assert result["attempts"] == 2
    assert result["window_minutes"] == 60
    assert result["diagnosis"]["root_cause_category"] == "database_unavailable"
    assert len(deps.llm.calls) == 2
    assert "60 minutes before the alert" in deps.llm.calls[1][1]
    assert query_windows_minutes(prom_server) == {18, 63}
    # the second look reads more log lines
    tails = [call["tail"] for call in deps.kube.log_calls]
    assert tails[0] < tails[-1]
    assert len(deps.reporter.states) == 1


def test_still_unsure_after_the_second_look_reports_anyway(make_deps):
    deps = make_deps([diagnosis_json("unknown", 0.3), diagnosis_json("app_errors", 0.4)])
    result = run(deps)

    assert result["trace"].count("diagnose") == 2
    assert result["trace"][-1] == "report"
    assert result["diagnosis"]["confidence"] == 0.4
    assert len(deps.reporter.states) == 1


def test_llm_failure_falls_back_to_unknown(make_deps):
    deps = make_deps([RuntimeError("provider down"), RuntimeError("provider down")])
    result = run(deps)

    assert result["diagnosis"]["root_cause_category"] == "unknown"
    assert result["diagnosis"]["confidence"] == 0.0
    assert result["trace"][-1] == "report"


def test_unparseable_reply_is_retried_once(make_deps):
    deps = make_deps(["sorry, I cannot do that", diagnosis_json("app_errors", 0.9)])
    result = run(deps)

    assert result["diagnosis"]["root_cause_category"] == "app_errors"
    assert len(deps.llm.calls) == 2
    assert "could not be used" in deps.llm.calls[1][1]
    assert result["attempts"] == 1


def test_target_deployment_comes_from_alert_labels():
    assert target_from_labels({"deployment": "postgres"}, "orders") == "postgres"
    assert target_from_labels({"pod": "orders-5c6b47fb7f-8gjsx"}, "x") == "orders"
    assert target_from_labels({}, "orders") == "orders"


def test_parse_time_handles_alertmanager_and_prometheus_formats():
    assert parse_time("2026-12-18T15:48:22.900123456Z") == datetime.fromisoformat("2026-12-18T15:48:22.900123+00:00")
    assert parse_time("0001-01-01T00:00:00Z") is None
    assert parse_time(None) is None
    assert parse_time(NOW.isoformat()) == NOW


def test_token_usage_is_summed_over_attempts(make_deps):
    deps = make_deps([diagnosis_json("unknown", 0.3), diagnosis_json("app_errors", 0.9)])
    result = run(deps)

    usage = result["llm_usage"]
    assert usage == {"model": "fake-model", "calls": 2, "prompt_tokens": 2000, "cached_prompt_tokens": 0, "completion_tokens": 400}
    assert deps.reporter.states[0]["llm_usage"]["calls"] == 2


def test_groq_client_reports_usage():
    import httpx

    from app.llm import GroqLLM, new_usage

    def handler(request):
        return httpx.Response(200, json={
            "choices": [{"message": {"content": "{}"}}],
            "usage": {"prompt_tokens": 3100, "completion_tokens": 420, "prompt_tokens_details": {"cached_tokens": 1024}},
        })

    llm = GroqLLM("test-key", "openai/gpt-oss-120b", httpx.Client(transport=httpx.MockTransport(handler)))
    usage = new_usage(llm.model)
    llm.complete_json("system", "user", usage=usage)
    llm.complete_json("system", "user", usage=usage)
    assert usage == {"model": "openai/gpt-oss-120b", "calls": 2, "prompt_tokens": 6200, "cached_prompt_tokens": 2048, "completion_tokens": 840}
