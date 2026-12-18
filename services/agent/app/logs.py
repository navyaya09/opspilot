"""Turns raw pod logs into a compact, errors-first summary for the prompt."""

import json
import re
from collections import Counter

from app.sanitize import clean_log_line

PROBE_PATHS = {"/health", "/ready", "/metrics"}
MAX_LINE = 300
# Plain-text lines (no JSON, no level) come from crashes before logging was configured: a
# traceback and its final "SomeError: message" line are errors, not chatter.
_EXCEPTION_TEXT = re.compile(r"Traceback \(most recent call last\)|\b[A-Z]\w*(?:Error|Exception)\b")


def _is_error(record: dict) -> bool:
    status = record.get("status")
    if "level" not in record and _EXCEPTION_TEXT.search(str(record.get("msg", ""))):
        return True
    return record.get("level") in ("ERROR", "CRITICAL", "WARNING") or (
        isinstance(status, int) and status >= 500
    )


def _is_noise(record: dict) -> bool:
    """Successful probe and scrape requests: frequent and uninformative."""
    status = record.get("status")
    return (
        record.get("msg") == "request"
        and record.get("path") in PROBE_PATHS
        and isinstance(status, int)
        and status < 400
    )


def _compact(record: dict) -> str:
    keep = {k: v for k, v in record.items() if k not in ("service", "client", "request_id")}
    text = json.dumps(keep, default=str)
    return text if len(text) <= MAX_LINE else text[: MAX_LINE - 3] + "..."


def _message_key(record: dict) -> str:
    if record.get("msg") == "request":
        return f'request {record.get("method", "")} {record.get("route") or record.get("path", "")} -> {record.get("status")}'
    error = f' error="{record["error"]}"' if record.get("error") else ""
    return f'{record.get("level", "?")} "{record.get("msg", "")}"{error}'


def summarize_logs(lines_by_pod: dict[str, list[str]], max_errors: int = 15, max_recent: int = 5) -> dict:
    records: list[tuple[str, dict]] = []
    for pod, lines in lines_by_pod.items():
        for line in lines:
            record = clean_log_line(line)
            if record is not None:
                records.append((pod, record))

    status_counts = Counter(
        str(r["status"]) for _, r in records if r.get("msg") == "request" and "status" in r and not _is_noise(r)
    )
    messages = Counter(_message_key(r) for _, r in records if not _is_noise(r))
    errors = [(pod, r) for pod, r in records if _is_error(r)]
    recent = [(pod, r) for pod, r in records if not _is_error(r) and not _is_noise(r)]

    return {
        "pods": sorted(lines_by_pod),
        "lines": len(records),
        "status_counts": dict(status_counts.most_common()),
        "top_messages": [f"{count}x {key}" for key, count in messages.most_common(8)],
        "error_samples": [f"[{pod}] {_compact(r)}" for pod, r in errors[-max_errors:]],
        "recent": [f"[{pod}] {_compact(r)}" for pod, r in recent[-max_recent:]],
    }
