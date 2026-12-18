"""Keeps the fault-injection ("chaos") settings out of everything the agent sees.

The orders service can inject faults on purpose. For the Phase 5 benchmark to be fair, the agent
must diagnose from symptoms only, so every piece of evidence passes through these filters:
  * PromQL queries may not reference chaos metrics (chaos_fault_active) at all;
  * metric series carrying a chaos-related name or label are dropped;
  * log lines about chaos configuration or the /admin API are dropped, and the per-request
    "chaos" field is stripped from request logs;
  * the final prompt is scrubbed of any line that still mentions chaos.
"""

import json
import re

_CHAOS = re.compile(r"chaos", re.IGNORECASE)

# Requests that are not user traffic: probes, scrapes and the admin API.
NON_USER_PATHS = "/health|/ready|/metrics|/admin/.*"


def mentions_chaos(text: str) -> bool:
    return bool(_CHAOS.search(text))


def check_query(promql: str) -> str:
    if mentions_chaos(promql):
        raise ValueError("evidence queries must not reference chaos metrics")
    return promql


def drop_chaos_series(series: list[dict]) -> list[dict]:
    """Remove any Prometheus series whose name or labels mention chaos."""
    return [
        s
        for s in series
        if not any(mentions_chaos(f"{k}={v}") for k, v in s.get("metric", {}).items())
    ]


def clean_labels(labels: dict) -> dict:
    return {k: v for k, v in labels.items() if not mentions_chaos(f"{k}={v}")}


def clean_log_line(line: str) -> dict | None:
    """Parse one log line; return None if it must not be shown to the agent."""
    line = line.strip()
    if not line:
        return None
    try:
        record = json.loads(line)
    except json.JSONDecodeError:
        return None if mentions_chaos(line) else {"msg": line}
    if not isinstance(record, dict):
        return None if mentions_chaos(line) else {"msg": line}

    if mentions_chaos(str(record.get("msg", ""))) or str(record.get("path", "")).startswith("/admin"):
        return None
    record.pop("chaos", None)  # request lines name the active faults; that would give it away
    if mentions_chaos(json.dumps(record, default=str)):
        return None
    return record


def scrub_text(text: str) -> str:
    """Last line of defence for the prompt: drop any line that still mentions chaos."""
    return "\n".join(line for line in text.splitlines() if not mentions_chaos(line))
