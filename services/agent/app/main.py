"""The agent's HTTP API: Alertmanager webhook, manual investigations, incidents and a UI page."""

import asyncio
import hashlib
import json
import logging
import uuid
from collections.abc import AsyncIterator, Callable
from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import BackgroundTasks, FastAPI, HTTPException
from fastapi.responses import HTMLResponse
from pydantic import BaseModel, Field

from app.config import Settings, load_settings
from app.github import GitHubIssues
from app.graph import Deps, InvestigationState, build_graph, parse_time
from app.kube import KubeClient
from app.llm import make_llm
from app.logging_config import configure_logging
from app.prometheus import PrometheusClient
from app.rag import RunbookIndex
from app.store import IncidentStore
from app.ui import render_incidents_page

logger = logging.getLogger("agent")
RUNBOOK_DIR = Path(__file__).resolve().parent.parent / "runbooks"


class InvestigateRequest(BaseModel):
    alert: str = Field(min_length=1, max_length=200)
    open_issue: bool = False  # manual runs don't open issues unless asked (avoids duplicates)


def dedup_key(alert: dict) -> str:
    labels = alert.get("labels", {})
    fingerprint = alert.get("fingerprint") or hashlib.sha256(
        json.dumps(labels, sort_keys=True).encode()
    ).hexdigest()[:16]
    return f'{labels.get("alertname", "unknown")}:{fingerprint}:{alert.get("startsAt", "")}'


def evidence_snapshot(state: InvestigationState) -> dict:
    return {
        "window_minutes": state.get("window_minutes"),
        "target": state.get("target"),
        "trace": state.get("trace", []),
        "metrics": state.get("metrics"),
        "logs": state.get("logs"),
        "k8s": state.get("k8s"),
        "runbooks": [{"name": r["name"], "score": r["score"]} for r in state.get("runbooks", [])],
        "prompt": state.get("prompt"),
        "llm_usage": state.get("llm_usage"),
    }


def create_app(
    settings: Settings | None = None,
    store: IncidentStore | None = None,
    github: GitHubIssues | None = None,
    prometheus: PrometheusClient | None = None,
    make_deps: Callable[[Settings, Callable], Deps] | None = None,
) -> FastAPI:
    settings = settings or load_settings()
    store = store or IncidentStore(settings.database_url)
    github = github or GitHubIssues(settings.github_token, settings.github_repo)
    prometheus = prometheus or PrometheusClient(settings.prometheus_url)
    issue_wanted: set[int] = set()  # incident ids that should get a GitHub issue

    def reporter(state: InvestigationState) -> dict:
        incident = store.complete(
            state["incident_id"], state["diagnosis"], evidence_snapshot(state), state["attempts"]
        )
        url = incident.github_issue_url
        if github.enabled and incident.id in issue_wanted and not url:
            try:
                url = github.open_issue(incident.to_dict(full=True))
                store.set_issue_url(incident.id, url)
            except Exception as exc:
                logger.warning("could not open GitHub issue", extra={"error": type(exc).__name__})
        logger.info(
            "incident diagnosed",
            extra={
                "incident_id": incident.id,
                "alert": incident.alert_name,
                "category": incident.root_cause_category,
                "confidence": incident.confidence,
                "attempts": incident.attempts,
            },
        )
        return {"incident_id": incident.id, "github_issue_url": url}

    def default_deps(settings: Settings, reporter: Callable) -> Deps:
        return Deps(
            settings=settings,
            prometheus=prometheus,
            kube=KubeClient(settings.namespace),
            llm=make_llm(settings),
            runbooks=RunbookIndex.from_directory(RUNBOOK_DIR),
            reporter=reporter,
        )

    graph = build_graph((make_deps or default_deps)(settings, reporter))

    def investigate(incident_id: int, alert: dict) -> None:
        logger.info("investigation started", extra={"incident_id": incident_id, "alert": alert["labels"].get("alertname")})
        try:
            graph.invoke({"alert": alert, "incident_id": incident_id})
        except Exception as exc:
            logger.exception("investigation failed", extra={"incident_id": incident_id})
            store.fail(incident_id, f"{type(exc).__name__}: {exc}")

    @asynccontextmanager
    async def lifespan(app: FastAPI) -> AsyncIterator[None]:
        for attempt in range(30):  # Postgres may still be starting
            try:
                await asyncio.to_thread(store.init)
                break
            except Exception as exc:
                logger.warning("database not ready", extra={"attempt": attempt + 1, "error": type(exc).__name__})
                await asyncio.sleep(2)
        else:
            raise RuntimeError("could not initialise the incident database")
        logger.info(
            "agent started",
            extra={"llm_provider": settings.llm_provider, "llm_model": settings.llm_model, "github_issues": github.enabled},
        )
        yield

    app = FastAPI(title="OpsPilot Agent", version="0.1.0", lifespan=lifespan)

    @app.get("/health")
    def health() -> dict:
        return {"status": "ok"}

    @app.post("/webhook/alertmanager", status_code=202)
    def alertmanager_webhook(payload: dict, background: BackgroundTasks) -> dict:
        accepted, duplicates = [], 0
        for alert in payload.get("alerts", []):
            if alert.get("status") != "firing":
                continue
            incident = store.create(dedup_key(alert), "alertmanager", alert, parse_time(alert.get("startsAt")))
            if incident is None:  # Alertmanager re-sends active alerts; investigate each firing once
                duplicates += 1
                continue
            issue_wanted.add(incident.id)
            background.add_task(investigate, incident.id, alert)
            accepted.append(incident.id)
        return {"accepted": accepted, "duplicates": duplicates}

    @app.post("/investigate")
    def investigate_now(request: InvestigateRequest) -> dict:
        """Investigate an alert by name now; uses the live alert's labels if it is active."""
        alert = {"labels": {"alertname": request.alert}, "annotations": {}, "startsAt": None}
        try:
            active = [a for a in prometheus.alerts() if a["labels"].get("alertname") == request.alert]
            active.sort(key=lambda a: a.get("state") != "firing")
            if active:
                alert = {"labels": active[0]["labels"], "annotations": active[0].get("annotations", {}), "startsAt": active[0].get("activeAt")}
        except Exception as exc:
            logger.warning("could not look up active alerts", extra={"error": type(exc).__name__})
        incident = store.create(f"manual:{request.alert}:{uuid.uuid4().hex}", "manual", alert, parse_time(alert["startsAt"]))
        if request.open_issue:
            issue_wanted.add(incident.id)
        investigate(incident.id, alert)
        return store.get(incident.id).to_dict(full=True) | {"context": None}

    @app.get("/incidents")
    def list_incidents(limit: int = 100) -> list[dict]:
        return [i.to_dict() for i in store.list(limit)]

    @app.get("/incidents/{incident_id}")
    def get_incident(incident_id: int) -> dict:
        incident = store.get(incident_id)
        if incident is None:
            raise HTTPException(404, "incident not found")
        return incident.to_dict(full=True)

    @app.get("/", response_class=HTMLResponse)
    def incidents_page() -> str:
        return render_incidents_page([i.to_dict(full=True) for i in store.list(100)])

    return app


def build_default_app() -> FastAPI:
    settings = load_settings()
    configure_logging(settings.log_level)
    return create_app(settings)


app = None  # created by uvicorn's factory mode: `uvicorn app.main:build_default_app --factory`
