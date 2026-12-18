"""The diagnosis schema, the prompts, and a forgiving parser for the LLM's JSON."""

import json
import re
from typing import Literal

from pydantic import BaseModel, Field, ValidationError, field_validator

CATEGORIES = (
    "app_errors",
    "high_latency",
    "memory_leak",
    "database_unavailable",
    "oom_crash_loop",
    "config_error",
    "image_pull_failure",
    "unknown",
)
Category = Literal[
    "app_errors",
    "high_latency",
    "memory_leak",
    "database_unavailable",
    "oom_crash_loop",
    "config_error",
    "image_pull_failure",
    "unknown",
]


class Diagnosis(BaseModel):
    root_cause_category: Category = "unknown"
    summary: str = ""
    confidence: float = Field(default=0.0)
    evidence: list[str] = Field(default_factory=list)
    suggested_fix: str = ""
    runbook_used: str | None = None

    @field_validator("root_cause_category", mode="before")
    @classmethod
    def normalize_category(cls, value: object) -> str:
        text = str(value or "").strip().lower().replace(" ", "_").replace("-", "_")
        return text if text in CATEGORIES else "unknown"

    @field_validator("confidence", mode="before")
    @classmethod
    def clamp_confidence(cls, value: object) -> float:
        text = str(value).strip() if value is not None else "0"
        try:
            number = float(text.rstrip("%"))
        except ValueError:
            return 0.0
        if text.endswith("%") or number >= 10:  # "85%" or 85 mean a percentage
            number /= 100
        return min(max(number, 0.0), 1.0)

    @field_validator("evidence", mode="before")
    @classmethod
    def coerce_evidence(cls, value: object) -> list[str]:
        if value is None:
            return []
        if isinstance(value, str):
            return [value]
        return [str(item) for item in value]

    @field_validator("runbook_used", mode="before")
    @classmethod
    def empty_runbook_is_none(cls, value: object) -> str | None:
        text = str(value).strip() if value is not None else ""
        return None if text.lower() in ("", "none", "null", "n/a") else text


class DiagnosisParseError(ValueError):
    pass


def extract_json(text: str) -> dict:
    """Parse a JSON object from an LLM reply, tolerating code fences and surrounding prose."""
    cleaned = re.sub(r"^```(?:json)?\s*|\s*```$", "", text.strip(), flags=re.IGNORECASE)
    try:
        data = json.loads(cleaned)
    except json.JSONDecodeError:
        start, end = cleaned.find("{"), cleaned.rfind("}")
        if start == -1 or end <= start:
            raise DiagnosisParseError("no JSON object found in the reply") from None
        try:
            data = json.loads(cleaned[start : end + 1])
        except json.JSONDecodeError as exc:
            raise DiagnosisParseError(f"invalid JSON: {exc}") from None
    if not isinstance(data, dict):
        raise DiagnosisParseError("reply is JSON but not an object")
    return data


def parse_diagnosis(text: str) -> Diagnosis:
    data = extract_json(text)
    try:
        return Diagnosis.model_validate(data)
    except ValidationError as exc:
        raise DiagnosisParseError(str(exc)) from None


def fallback_diagnosis(reason: str) -> Diagnosis:
    return Diagnosis(summary=f"No usable diagnosis: {reason}", confidence=0.0)


SYSTEM_PROMPT = """\
You are OpsPilot, an SRE assistant that finds the root cause of alerts in a Kubernetes service.
Use only the evidence you are given. Classify the root cause as exactly one of:
- app_errors: the application itself fails requests (HTTP 500s, unhandled exceptions in logs)
  while pods are running and the database is reachable.
- high_latency: requests are slow (high p95 latency) without matching errors, crashes or
  database connection failures.
- memory_leak: resident memory of a running process grows steadily and pods have not yet been
  OOM-killed.
- database_unavailable: the application cannot reach its database (connection errors in logs,
  readiness probes failing, HTTP 503 "database unavailable").
- oom_crash_loop: containers are killed for exceeding their memory limit (OOMKilled, exit code
  137) and restarted; restart counts rise and CrashLoopBackOff may follow.
- config_error: containers exit right after starting because of invalid configuration or a
  startup exception (termination reason Error, exit code 1, CrashLoopBackOff, an exception such
  as ValueError or KeyError in the logs), with memory far below the limit. Often only the pods
  of a new rollout are affected while the previous pods keep serving.
- image_pull_failure: new pods cannot start because their container image cannot be pulled
  (ErrImagePull, ImagePullBackOff, "not found" or "manifest unknown" in events), typically after
  a deploy with a wrong image name or tag; pods of the previous version keep serving.
- unknown: the evidence does not support any category (including when everything looks
  healthy).

Reply with one JSON object and nothing else:
{
  "root_cause_category": "<one of the categories>",
  "summary": "<2-3 sentences: what is happening and why>",
  "confidence": <0.0-1.0; below 0.6 when evidence is thin, missing or contradictory>,
  "evidence": ["<3-6 short items quoting specific numbers, log messages or events>"],
  "suggested_fix": "<concrete next steps>",
  "runbook_used": "<file name of the runbook you relied on, or null>"
}"""


def retry_prompt(error: str) -> str:
    return (
        f"Your previous reply could not be used ({error}). Reply again with only the JSON object "
        "described in the instructions, using one of the listed categories."
    )
