"""One incident and at most one GitHub issue per alert firing."""

import httpx
import pytest
from fastapi.testclient import TestClient

from app.github import GitHubIssues, marker
from app.main import create_app
from app.store import IncidentStore
from tests.conftest import ALERT, diagnosis_json

INCIDENT = {
    "id": 1,
    "dedup_key": "HighErrorRate:abc123:2026-12-18T15:57:00Z",
    "alert_name": "HighErrorRate",
    "starts_at": "2026-12-18T15:57:00Z",
    "root_cause_category": "app_errors",
    "confidence": 0.9,
    "summary": "500s from the orders service.",
    "evidence": ["error_rate 48%"],
    "suggested_fix": "Roll back.",
    "runbook_used": "app-errors.md",
}


class FakeGitHubAPI:
    def __init__(self, existing: list[dict] | None = None) -> None:
        self.existing = existing or []
        self.created: list[dict] = []

    def handler(self, request: httpx.Request) -> httpx.Response:
        if request.method == "GET":
            return httpx.Response(200, json=self.existing + self.created)
        issue = {**__import__("json").loads(request.content), "html_url": f"https://github.test/issues/{len(self.created) + 1}"}
        self.created.append(issue)
        return httpx.Response(201, json=issue)

    def client(self) -> GitHubIssues:
        return GitHubIssues("token", "owner/repo", httpx.Client(transport=httpx.MockTransport(self.handler)))


@pytest.fixture
def store() -> IncidentStore:
    s = IncidentStore("sqlite://")
    s.init()
    return s


def make_client(settings, store, prometheus, make_deps, github, replies=None):
    deps = make_deps(replies or [diagnosis_json("app_errors", 0.9)] * 5)
    app = create_app(
        settings,
        store=store,
        github=github,
        prometheus=prometheus,
        make_deps=lambda s, reporter: (setattr(deps, "reporter", reporter), deps)[1],
    )
    return TestClient(app), deps


def test_store_rejects_a_second_incident_for_the_same_firing(store):
    assert store.create("k1", "alertmanager", ALERT, None) is not None
    assert store.create("k1", "alertmanager", ALERT, None) is None
    assert len(store.list()) == 1


def test_repeated_webhook_notifications_investigate_once(settings, store, prometheus, make_deps):
    github_api = FakeGitHubAPI()
    client, deps = make_client(settings, store, prometheus, make_deps, github_api.client())
    payload = {"status": "firing", "alerts": [ALERT]}

    with client:
        first = client.post("/webhook/alertmanager", json=payload)
        second = client.post("/webhook/alertmanager", json=payload)  # Alertmanager repeat

    assert first.status_code == 202 and first.json()["accepted"] == [1]
    assert second.json() == {"accepted": [], "duplicates": 1}
    assert len(deps.llm.calls) == 1
    assert len(github_api.created) == 1
    incident = store.get(1)
    assert incident.status == "diagnosed"
    assert incident.github_issue_url == "https://github.test/issues/1"


def test_a_new_firing_of_the_same_alert_is_a_new_incident(settings, store, prometheus, make_deps):
    client, _ = make_client(settings, store, prometheus, make_deps, FakeGitHubAPI().client())
    refired = ALERT | {"startsAt": "2026-12-18T17:00:00Z"}
    with client:
        client.post("/webhook/alertmanager", json={"alerts": [ALERT]})
        client.post("/webhook/alertmanager", json={"alerts": [refired]})
    assert len(store.list()) == 2


def test_resolved_alerts_are_ignored(settings, store, prometheus, make_deps):
    client, deps = make_client(settings, store, prometheus, make_deps, FakeGitHubAPI().client())
    with client:
        response = client.post("/webhook/alertmanager", json={"alerts": [ALERT | {"status": "resolved"}]})
    assert response.json() == {"accepted": [], "duplicates": 0}
    assert deps.llm.calls == []


def test_manual_investigation_opens_no_issue_unless_asked(settings, store, prometheus, make_deps):
    github_api = FakeGitHubAPI()
    client, _ = make_client(settings, store, prometheus, make_deps, github_api.client())
    with client:
        quiet = client.post("/investigate", json={"alert": "HighErrorRate"})
        loud = client.post("/investigate", json={"alert": "HighErrorRate", "open_issue": True})
    assert quiet.json()["github_issue_url"] is None
    assert loud.json()["github_issue_url"] == "https://github.test/issues/1"
    assert len(github_api.created) == 1


def test_github_reuses_an_existing_issue_with_the_same_marker():
    github_api = FakeGitHubAPI(
        existing=[{"html_url": "https://github.test/issues/42", "body": f"old\n{marker(INCIDENT['dedup_key'])}"}]
    )
    assert github_api.client().open_issue(INCIDENT) == "https://github.test/issues/42"
    assert github_api.created == []


def test_github_creates_a_labelled_issue_with_the_marker():
    github_api = FakeGitHubAPI()
    url = github_api.client().open_issue(INCIDENT)
    assert url == "https://github.test/issues/1"
    issue = github_api.created[0]
    assert issue["labels"] == ["opspilot", "app_errors"]
    assert marker(INCIDENT["dedup_key"]) in issue["body"]
    assert issue["title"].startswith("[OpsPilot] HighErrorRate: app_errors")


def test_github_is_disabled_without_a_token():
    assert not GitHubIssues("", "owner/repo").enabled
    assert not GitHubIssues("token", "").enabled
