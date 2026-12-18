"""Prometheus evidence: a fixed set of PromQL queries, summarised into short readable lines."""

import math
from datetime import datetime

import httpx

from app.sanitize import NON_USER_PATHS, check_query, drop_chaos_series


class PrometheusClient:
    def __init__(self, base_url: str, http: httpx.Client | None = None) -> None:
        self.base_url = base_url.rstrip("/")
        self.http = http or httpx.Client(timeout=10)

    def query_range(self, promql: str, start: datetime, end: datetime, step_s: int) -> list[dict]:
        response = self.http.get(
            f"{self.base_url}/api/v1/query_range",
            params={
                "query": check_query(promql),
                "start": start.timestamp(),
                "end": end.timestamp(),
                "step": step_s,
            },
        )
        response.raise_for_status()
        return drop_chaos_series(response.json()["data"]["result"])

    def alerts(self) -> list[dict]:
        response = self.http.get(f"{self.base_url}/api/v1/alerts")
        response.raise_for_status()
        return response.json()["data"]["alerts"]


def evidence_queries(namespace: str, target: str) -> dict[str, tuple[str, str, str]]:
    """name -> (PromQL, unit, description). User traffic only; never the chaos metrics."""
    traffic = f'namespace="{namespace}", job="{target}", path!~"{NON_USER_PATHS}"'
    pods = f'namespace="{namespace}", job="{target}"'
    return {
        "error_rate": (
            f'sum(rate(http_requests_total{{{traffic}, status=~"5.."}}[1m]))'
            f" / sum(rate(http_requests_total{{{traffic}}}[1m]))",
            "ratio",
            "share of user requests answered with 5xx",
        ),
        "requests_by_status": (
            f"sum by (status) (rate(http_requests_total{{{traffic}}}[1m]))",
            "rps",
            "user requests per second by HTTP status",
        ),
        "p95_latency": (
            "histogram_quantile(0.95, sum by (le) "
            f"(rate(http_request_duration_seconds_bucket{{{traffic}}}[2m])))",
            "seconds",
            "95th percentile request duration",
        ),
        "memory_per_pod": (
            f"process_resident_memory_bytes{{{pods}}}",
            "bytes",
            "resident memory of each process",
        ),
        "memory_limit": (
            f'max(kube_pod_container_resource_limits{{namespace="{namespace}", '
            f'container="{target}", resource="memory"}})',
            "bytes",
            "container memory limit",
        ),
        "ready_replicas": (
            f'sum(kube_deployment_status_replicas_available{{namespace="{namespace}", '
            f'deployment="{target}"}})',
            "count",
            "ready replicas",
        ),
        "desired_replicas": (
            f'sum(kube_deployment_spec_replicas{{namespace="{namespace}", deployment="{target}"}})',
            "count",
            "desired replicas",
        ),
        "restarts": (
            f'sum by (pod) (increase(kube_pod_container_status_restarts_total{{namespace="{namespace}", '
            f'container="{target}"}}[5m]))',
            "count",
            "container restarts per pod over the previous 5 minutes",
        ),
    }


def format_value(value: float, unit: str) -> str:
    if unit == "ratio":
        return f"{value * 100:.1f}%"
    if unit == "seconds":
        return f"{value * 1000:.0f}ms" if value < 1 else f"{value:.2f}s"
    if unit == "bytes":
        return f"{value / 2**20:.0f}MiB"
    if unit == "rps":
        return f"{value:.2f}/s"
    return f"{value:.0f}" if float(value).is_integer() else f"{value:.1f}"


def summarize_series(series: list[dict], unit: str, points: int = 6) -> list[str]:
    """One line per series: now/min/max and a short trend from oldest to newest."""
    lines = []
    for s in series:
        values = [float(v) for _, v in s.get("values", [])]
        values = [v for v in values if math.isfinite(v)]
        metric = s.get("metric", {})
        label = metric.get("pod") or (f"status {metric['status']}" if "status" in metric else "value")
        if not values:
            lines.append(f"{label}: no data")
            continue
        step = max(1, len(values) // points)
        trend = " -> ".join(format_value(v, unit) for v in values[::step][-points:])
        lines.append(
            f"{label}: now {format_value(values[-1], unit)}, min {format_value(min(values), unit)}, "
            f"max {format_value(max(values), unit)}; trend {trend}"
        )
    return lines or ["no data"]
