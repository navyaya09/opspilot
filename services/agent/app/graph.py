"""The investigation graph.

    parse_alert -> gather_metrics -> gather_logs -> gather_k8s -> retrieve_runbooks -> diagnose
                        ^                                                               |
                        |                       confidence < threshold (first try only) |
                        +----------------------------- widen_window <-------------------+
                                                                                        |
                                                                          otherwise -> report

Each node is a plain function (state, deps) -> partial state update. External systems live in
`Deps`, so tests can swap in fakes.
"""

import logging
import operator
import re
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from functools import partial
from typing import Annotated, Any, Callable, TypedDict

from langgraph.graph import END, START, StateGraph

from app.config import Settings
from app.diagnosis import (
    SYSTEM_PROMPT,
    DiagnosisParseError,
    fallback_diagnosis,
    parse_diagnosis,
    retry_prompt,
)
from app.llm import new_usage
from app.logs import summarize_logs
from app.prometheus import evidence_queries, summarize_series
from app.prompt import build_user_prompt
from app.rag import RunbookIndex
from app.sanitize import clean_labels, scrub_text

logger = logging.getLogger("agent.graph")

MAX_ATTEMPTS = 2  # the first look plus one wider look
# Warning events last seen earlier than this before the alert (a probe failing while a pod started
# up, a rollout an hour ago) describe history, not the incident, and must not steer retrieval.
# Alerts fire 1-2 minutes after a fault starts, and ongoing warnings keep refreshing last_seen.
EVENT_LOOKBACK = timedelta(minutes=3)


class InvestigationState(TypedDict, total=False):
    alert: dict  # raw alert: labels, annotations, startsAt
    incident_id: int
    name: str
    labels: dict
    annotations: dict
    starts_at: str  # ISO 8601, UTC
    target: str  # deployment under investigation
    window_minutes: int
    attempts: int
    metrics: dict
    logs: dict
    k8s: dict
    runbooks: list[dict]
    prompt: str
    llm_usage: dict  # model, calls and tokens over all diagnose attempts
    diagnosis: dict
    report: dict
    trace: Annotated[list[str], operator.add]  # nodes visited, in order


def utcnow() -> datetime:
    return datetime.now(timezone.utc)


@dataclass
class Deps:
    settings: Settings
    prometheus: Any  # PrometheusClient
    kube: Any  # KubeClient
    llm: Any  # LLMClient
    runbooks: RunbookIndex
    reporter: Callable[[InvestigationState], dict]
    now: Callable[[], datetime] = field(default=utcnow)


# --- helpers ------------------------------------------------------------------------------


def parse_time(value: object) -> datetime | None:
    if not value:
        return None
    text = re.sub(r"(\.\d{6})\d+", r"\1", str(value).strip().replace("Z", "+00:00"))
    try:
        parsed = datetime.fromisoformat(text)
    except ValueError:
        return None
    if parsed.year < 2000:  # Alertmanager's "zero" time
        return None
    return parsed if parsed.tzinfo else parsed.replace(tzinfo=timezone.utc)


def target_from_labels(labels: dict, default: str) -> str:
    if labels.get("deployment"):
        return labels["deployment"]
    pod = labels.get("pod", "")
    if pod.count("-") >= 2:  # <deployment>-<replicaset hash>-<pod suffix>
        return pod.rsplit("-", 2)[0]
    return default


def evidence_window(state: InvestigationState, deps: Deps) -> tuple[datetime, datetime]:
    end = deps.now()
    starts_at = datetime.fromisoformat(state["starts_at"])
    return min(starts_at, end) - timedelta(minutes=state["window_minutes"]), end


# --- nodes --------------------------------------------------------------------------------


def parse_alert(state: InvestigationState, deps: Deps) -> dict:
    alert = state["alert"]
    labels = clean_labels(alert.get("labels", {}))
    starts_at = parse_time(alert.get("startsAt")) or deps.now()
    return {
        "name": labels.get("alertname", "unknown"),
        "labels": labels,
        "annotations": clean_labels(alert.get("annotations", {})),
        "starts_at": starts_at.isoformat(),
        "target": target_from_labels(labels, deps.settings.target_deployment),
        "window_minutes": deps.settings.window_minutes,
        "attempts": 0,
        "trace": ["parse_alert"],
    }


def gather_metrics(state: InvestigationState, deps: Deps) -> dict:
    start, end = evidence_window(state, deps)
    step = max(15, int((end - start).total_seconds() // 60))  # about 60 points per series
    metrics = {}
    for name, (promql, unit, description) in evidence_queries(
        deps.settings.namespace, state["target"]
    ).items():
        try:
            lines = summarize_series(deps.prometheus.query_range(promql, start, end, step), unit)
        except Exception as exc:  # one failed query shouldn't stop the investigation
            lines = [f"query failed ({type(exc).__name__})"]
        metrics[name] = {"description": description, "lines": lines}
    return {"metrics": metrics, "trace": ["gather_metrics"]}


def gather_logs(state: InvestigationState, deps: Deps) -> dict:
    start, end = evidence_window(state, deps)
    since = int((end - start).total_seconds())
    tail = 500 if state.get("attempts", 0) == 0 else 2000
    try:
        deployment = deps.kube.deployment(state["target"])
        pods = deps.kube.pods(deployment["selector"])
    except Exception as exc:
        return {"logs": {"error": f"could not list pods ({type(exc).__name__})"}, "trace": ["gather_logs"]}

    lines_by_pod = {}
    for pod in pods:
        lines: list[str] = []
        try:
            if pod["restarts"]:  # the container that crashed or was killed has the interesting end
                lines += deps.kube.logs(pod["name"], pod["container"], since, tail // 2, previous=True)
            lines += deps.kube.logs(pod["name"], pod["container"], since, tail)
        except Exception as exc:
            lines.append(f"could not read logs ({type(exc).__name__})")
        lines_by_pod[pod["name"]] = lines
    return {"logs": summarize_logs(lines_by_pod), "trace": ["gather_logs"]}


def gather_k8s(state: InvestigationState, deps: Deps) -> dict:
    start, _ = evidence_window(state, deps)
    try:
        deployment = deps.kube.deployment(state["target"])
        pods = deps.kube.pods(deployment.pop("selector"))
        names = {state["target"]} | {p["name"] for p in pods} | {p["name"].rsplit("-", 1)[0] for p in pods}
        events = deps.kube.events(names, since=start)[:15]
    except Exception as exc:
        return {"k8s": {"error": f"kubernetes API failed ({type(exc).__name__})"}, "trace": ["gather_k8s"]}
    return {"k8s": {"deployment": deployment, "pods": pods, "events": events}, "trace": ["gather_k8s"]}


def retrieval_query(state: InvestigationState) -> list[tuple[str, float]]:
    """Weighted query fields for runbook retrieval, strongest signals first.

    Normal events (Scheduled, Pulled, Started...) are routine lifecycle noise and are left out;
    so are Warning events from well before the alert.
    """
    k8s, logs = state.get("k8s", {}), state.get("logs", {})
    pods = k8s.get("pods", [])
    starts_at = parse_time(state.get("starts_at"))
    since = starts_at - EVENT_LOOKBACK if starts_at else None
    warnings = [
        e
        for e in k8s.get("events", [])
        if e.get("type") == "Warning"
        and (since is None or (parse_time(e.get("last_seen")) or since) >= since)
    ]
    reasons = [(p.get("last_termination") or {}).get("reason") or "" for p in pods]
    reasons += [p.get("waiting_reason") or "" for p in pods]
    return [
        (state["name"], 3.0),  # the alert name is the strongest prior ("Typical alerts" in runbooks)
        (" ".join(state.get("annotations", {}).values()), 1.0),  # generic prose: "service", "failed"
        (" ".join(reasons), 2.0),
        (" ".join(logs.get("top_messages", [])), 2.0),
        (" ".join(f'{e["reason"]} {e["message"]}' for e in warnings), 1.0),
    ]


def retrieve_runbooks(state: InvestigationState, deps: Deps) -> dict:
    hits = deps.runbooks.search(retrieval_query(state), top_k=2)
    return {
        "runbooks": [
            {"name": rb.name, "title": rb.title, "score": round(score, 2), "text": rb.text}
            for rb, score in hits
        ],
        "trace": ["retrieve_runbooks"],
    }


def diagnose(state: InvestigationState, deps: Deps) -> dict:
    prompt = scrub_text(build_user_prompt(state, deps.settings.namespace))
    usage = dict(state.get("llm_usage") or new_usage(deps.llm.model))
    try:
        reply = deps.llm.complete_json(SYSTEM_PROMPT, prompt, usage=usage)
        try:
            diagnosis = parse_diagnosis(reply)
        except DiagnosisParseError as exc:  # ask once for a corrected answer
            diagnosis = parse_diagnosis(
                deps.llm.complete_json(SYSTEM_PROMPT, f"{prompt}\n\n{retry_prompt(str(exc))}", usage=usage)
            )
    except DiagnosisParseError as exc:
        diagnosis = fallback_diagnosis(f"unparseable LLM reply ({exc})")
    except Exception as exc:
        logger.warning("LLM call failed", extra={"error": f"{type(exc).__name__}: {exc}"})
        diagnosis = fallback_diagnosis(f"LLM call failed ({type(exc).__name__})")
    return {
        "diagnosis": diagnosis.model_dump(),
        "attempts": state.get("attempts", 0) + 1,
        "prompt": prompt,
        "llm_usage": usage,
        "trace": ["diagnose"],
    }


def widen_window(state: InvestigationState, deps: Deps) -> dict:
    return {"window_minutes": deps.settings.wide_window_minutes, "trace": ["widen_window"]}


def report(state: InvestigationState, deps: Deps) -> dict:
    return {"report": deps.reporter(state), "trace": ["report"]}


def route_after_diagnosis(state: InvestigationState, deps: Deps) -> str:
    unsure = state["diagnosis"]["confidence"] < deps.settings.confidence_threshold
    return "widen_window" if unsure and state["attempts"] < MAX_ATTEMPTS else "report"


# --- wiring -------------------------------------------------------------------------------


def build_graph(deps: Deps):
    graph = StateGraph(InvestigationState)
    for node in (
        parse_alert,
        gather_metrics,
        gather_logs,
        gather_k8s,
        retrieve_runbooks,
        diagnose,
        widen_window,
        report,
    ):
        graph.add_node(node.__name__, partial(node, deps=deps))

    graph.add_edge(START, "parse_alert")
    graph.add_edge("parse_alert", "gather_metrics")
    graph.add_edge("gather_metrics", "gather_logs")
    graph.add_edge("gather_logs", "gather_k8s")
    graph.add_edge("gather_k8s", "retrieve_runbooks")
    graph.add_edge("retrieve_runbooks", "diagnose")
    graph.add_conditional_edges(
        "diagnose",
        partial(route_after_diagnosis, deps=deps),
        {"widen_window": "widen_window", "report": "report"},
    )
    graph.add_edge("widen_window", "gather_metrics")
    graph.add_edge("report", END)
    return graph.compile()
