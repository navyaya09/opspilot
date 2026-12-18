import pytest
from fastapi.testclient import TestClient

from app.main import create_app
from app.rag import RunbookIndex
from app.store import IncidentStore
from tests.conftest import ALERT, RUNBOOKS, diagnosis_json


@pytest.mark.parametrize(
    ("query", "expected"),
    [
        ("HighErrorRate unhandled error RuntimeError request -> 500", "app-errors.md"),
        ("ServiceNotReady database error readiness check failed OperationalError Connection refused 503", "database-unavailable.md"),
        ("PodRestarting OOMKilled exit code 137 restarts", "oom-crash-loop.md"),
        ("MemoryGrowing resident memory keeps growing", "memory-leak.md"),
        ("HighLatency p95 latency above 1s slow duration_ms", "high-latency.md"),
        ("ImagePullFailing ImagePullBackOff ErrImagePull Failed to pull image not found", "image-pull-failure.md"),
        ("PodRestarting Error exit code 1 CrashLoopBackOff ValueError: Unknown level traceback", "config-error.md"),
    ],
)
def test_bm25_retrieves_the_matching_runbook(query, expected):
    hits = RunbookIndex.from_directory(RUNBOOKS).search(query)
    assert hits[0][0].name == expected


def test_runbooks_never_mention_fault_injection():
    for runbook in RunbookIndex.from_directory(RUNBOOKS).runbooks:
        assert "chaos" not in runbook.text.lower(), runbook.name


@pytest.fixture
def client(settings, prometheus, make_deps):
    store = IncidentStore("sqlite://")
    store.init()
    deps = make_deps([diagnosis_json("app_errors", 0.9)])
    app = create_app(
        settings, store=store, prometheus=prometheus,
        make_deps=lambda s, reporter: (setattr(deps, "reporter", reporter), deps)[1],
    )
    with TestClient(app) as test_client:
        test_client.post("/webhook/alertmanager", json={"alerts": [ALERT]})
        yield test_client


def test_list_and_get_incidents(client):
    incidents = client.get("/incidents").json()
    assert len(incidents) == 1
    assert incidents[0]["root_cause_category"] == "app_errors"
    assert incidents[0]["status"] == "diagnosed"

    detail = client.get(f'/incidents/{incidents[0]["id"]}').json()
    assert detail["evidence"]
    assert detail["context"]["prompt"]  # the evidence the diagnosis was based on is stored
    assert detail["context"]["trace"][-1] == "diagnose"  # saved by the report node itself


def test_missing_incident_is_404(client):
    assert client.get("/incidents/999").status_code == 404


def test_html_page_lists_incidents(client):
    page = client.get("/")
    assert page.status_code == 200
    assert "text/html" in page.headers["content-type"]
    assert "HighErrorRate" in page.text and "app_errors" in page.text


def test_health(client):
    assert client.get("/health").json() == {"status": "ok"}
