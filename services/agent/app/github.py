"""Opens one GitHub issue per incident, never two for the same alert firing."""

import logging

import httpx

logger = logging.getLogger("agent.github")

API = "https://api.github.com"
LABEL = "opspilot"


def marker(dedup_key: str) -> str:
    """Hidden in the issue body, so duplicates are found even if the agent's database is reset."""
    return f"<!-- opspilot-incident: {dedup_key} -->"


def render_issue(incident: dict) -> tuple[str, str]:
    confidence = incident.get("confidence") or 0
    title = f'[OpsPilot] {incident["alert_name"]}: {incident["root_cause_category"]} ({confidence:.0%} confidence)'
    evidence = "\n".join(f"- {item}" for item in incident.get("evidence") or []) or "- (none)"
    body = f"""\
**Alert:** `{incident["alert_name"]}`, firing since {incident.get("starts_at")}
**Root cause:** `{incident["root_cause_category"]}` ({confidence:.0%} confidence)
**Runbook:** {incident.get("runbook_used") or "none"}

### Summary
{incident.get("summary") or ""}

### Evidence
{evidence}

### Suggested fix
{incident.get("suggested_fix") or ""}

---
_Opened automatically by the OpsPilot agent (incident #{incident["id"]})._
{marker(incident["dedup_key"])}
"""
    return title, body


class GitHubIssues:
    def __init__(self, token: str, repo: str, http: httpx.Client | None = None) -> None:
        self._token = token
        self.repo = repo
        self.http = http or httpx.Client(timeout=15)

    @property
    def enabled(self) -> bool:
        return bool(self._token and self.repo)

    def _headers(self) -> dict:
        return {
            "Authorization": f"Bearer {self._token}",
            "Accept": "application/vnd.github+json",
            "X-GitHub-Api-Version": "2022-11-28",
        }

    def find_existing(self, dedup_key: str) -> str | None:
        response = self.http.get(
            f"{API}/repos/{self.repo}/issues",
            params={"state": "all", "labels": LABEL, "per_page": 100},
            headers=self._headers(),
        )
        response.raise_for_status()
        for issue in response.json():
            if marker(dedup_key) in (issue.get("body") or ""):
                return issue["html_url"]
        return None

    def open_issue(self, incident: dict) -> str:
        existing = self.find_existing(incident["dedup_key"])
        if existing:
            logger.info("issue already exists", extra={"incident_id": incident["id"], "url": existing})
            return existing
        title, body = render_issue(incident)
        response = self.http.post(
            f"{API}/repos/{self.repo}/issues",
            json={"title": title, "body": body, "labels": [LABEL, incident["root_cause_category"]]},
            headers=self._headers(),
        )
        response.raise_for_status()
        url = response.json()["html_url"]
        logger.info("issue opened", extra={"incident_id": incident["id"], "url": url})
        return url
