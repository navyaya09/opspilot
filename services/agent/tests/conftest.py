"""Fakes for Prometheus, Kubernetes, the LLM and the reporter, plus shared fixtures.

Prometheus is faked at the HTTP level (httpx.MockTransport), so the real PrometheusClient and
its chaos filters run in every test. Every fake also serves fault-injection data on purpose, so
tests can prove it never reaches the agent.
"""

import json
from datetime import datetime, timedelta, timezone
from pathlib import Path

import httpx
import pytest

from app.config import Settings
from app.graph import Deps
from app.prometheus import PrometheusClient
from app.rag import RunbookIndex

NOW = datetime(2026, 12, 18, 16, 0, tzinfo=timezone.utc)
RUNBOOKS = Path(__file__).resolve().parent.parent / "runbooks"

ALERT = {
    "status": "firing",
    "labels": {"alertname": "HighErrorRate", "severity": "critical", "service": "orders", "team": "opspilot"},
    "annotations": {"summary": "Orders service 5xx error rate is above 5%"},
    "startsAt": (NOW - timedelta(minutes=3)).isoformat().replace("+00:00", "Z"),
    "fingerprint": "abc123",
}


def diagnosis_json(category: str, confidence: float) -> str:
    return json.dumps(
        {
            "root_cause_category": category,
            "summary": f"Looks like {category}.",
            "confidence": confidence,
            "evidence": ["error_rate now 48%", "unhandled error x30"],
            "suggested_fix": "Roll back the last deployment.",
            "runbook_used": "app-errors.md",
        }
    )


class FakePrometheusServer:
    """Answers query_range with one series per query, plus a chaos series that must be filtered."""

    def __init__(self) -> None:
        self.queries: list[dict] = []

    def handler(self, request: httpx.Request) -> httpx.Response:
        if request.url.path == "/api/v1/alerts":
            return httpx.Response(200, json={"data": {"alerts": []}})
        params = dict(request.url.params)
        self.queries.append(params)
        start, end = float(params["start"]), float(params["end"])
        values = [[start + i * (end - start) / 5, str(0.1 * i)] for i in range(6)]
        result = [
            {"metric": {"pod": "orders-abc-1"}, "values": values},
            {"metric": {"__name__": "chaos_fault_active", "fault": "errors"}, "values": [[end, "1"]]},
        ]
        return httpx.Response(200, json={"status": "success", "data": {"result": result}})


class FakeKube:
    POD = "orders-5c6b47fb7f-8gjsx"

    def __init__(self) -> None:
        self.log_calls: list[dict] = []

    def deployment(self, name: str) -> dict:
        return {"name": name, "desired": 2, "ready": 2, "available": 2, "selector": {"app": name}}

    def pods(self, selector: dict) -> list[dict]:
        return [
            {
                "name": self.POD,
                "phase": "Running",
                "ready": True,
                "restarts": 0,
                "container": "orders",
                "waiting_reason": None,
                "last_termination": None,
                "started_at": "2026-12-18T15:00:00+00:00",
            }
        ]

    def logs(self, pod, container, since_seconds, tail_lines, previous=False) -> list[str]:
        self.log_calls.append({"pod": pod, "since": since_seconds, "tail": tail_lines, "previous": previous})
        line = lambda **kw: json.dumps({"ts": "2026-12-18T15:58:00Z", "service": "orders", **kw})  # noqa: E731
        return [
            line(level="WARNING", msg="chaos config updated", chaos={"error_rate": 0.5}),
            line(level="INFO", msg="request", method="POST", path="/admin/chaos", route="/admin/chaos", status=200),
            line(level="ERROR", msg="unhandled error", path="/products", error="RuntimeError: boom"),
            line(level="ERROR", msg="request", method="GET", path="/products", route="/products", status=500, chaos=["errors"]),
            line(level="INFO", msg="request", method="GET", path="/health", route="/health", status=200),
            line(level="INFO", msg="request", method="GET", path="/products", route="/products", status=200),
            "plain text line: chaos reset",
        ]

    def events(self, object_names: set[str], since: datetime) -> list[dict]:
        return [
            {
                "type": "Normal",
                "reason": "Pulled",
                "object": f"pod/{self.POD}",
                "message": "Container image already present",
                "count": 1,
                "last_seen": "2026-12-18T15:00:00+00:00",
            }
        ]


class FakeLLM:
    model = "fake-model"

    def __init__(self, replies: list) -> None:
        self.replies = list(replies)
        self.calls: list[tuple[str, str]] = []

    def complete_json(self, system: str, user: str, usage: dict | None = None) -> str:
        self.calls.append((system, user))
        reply = self.replies.pop(0) if self.replies else diagnosis_json("unknown", 0.1)
        if isinstance(reply, Exception):
            raise reply
        if usage is not None:  # pretend every call reads 1000 tokens and writes 200
            usage["calls"] += 1
            usage["prompt_tokens"] += 1000
            usage["completion_tokens"] += 200
        return reply


class FakeReporter:
    def __init__(self) -> None:
        self.states: list[dict] = []

    def __call__(self, state: dict) -> dict:
        self.states.append(dict(state))
        return {"incident_id": state.get("incident_id"), "github_issue_url": None}


@pytest.fixture
def settings() -> Settings:
    return Settings(database_url="sqlite://", prometheus_url="http://prometheus.test")


@pytest.fixture
def prom_server() -> FakePrometheusServer:
    return FakePrometheusServer()


@pytest.fixture
def prometheus(settings, prom_server) -> PrometheusClient:
    return PrometheusClient(settings.prometheus_url, httpx.Client(transport=httpx.MockTransport(prom_server.handler)))


@pytest.fixture
def make_deps(settings, prometheus):
    """make_deps(llm_replies=[...], reporter=None) -> Deps wired with fakes."""

    def _make(llm_replies: list | None = None, reporter=None) -> Deps:
        return Deps(
            settings=settings,
            prometheus=prometheus,
            kube=FakeKube(),
            llm=FakeLLM(llm_replies or [diagnosis_json("app_errors", 0.9)]),
            runbooks=RunbookIndex.from_directory(RUNBOOKS),
            reporter=reporter or FakeReporter(),
            now=lambda: NOW,
        )

    return _make
