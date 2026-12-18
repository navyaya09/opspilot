"""A single, dependency-free HTML page listing incidents and their diagnoses."""

from html import escape

COLORS = {
    "app_errors": "#d1495b",
    "high_latency": "#edae49",
    "memory_leak": "#8e6cbf",
    "database_unavailable": "#00798c",
    "oom_crash_loop": "#30638e",
    "config_error": "#c05c1e",
    "image_pull_failure": "#5b8c5a",
    "unknown": "#888",
}


def _row(incident: dict) -> str:
    category = incident.get("root_cause_category") or incident["status"]
    color = COLORS.get(category, "#888")
    confidence = f'{incident["confidence"]:.0%}' if incident.get("confidence") is not None else "–"
    evidence = "".join(f"<li>{escape(e)}</li>" for e in incident.get("evidence") or [])
    issue = (
        f'<a href="{escape(incident["github_issue_url"])}">issue</a>' if incident.get("github_issue_url") else ""
    )
    details = f"""
      <details><summary>{escape(incident.get("summary") or incident.get("error") or "")}</summary>
        <p><b>Evidence</b></p><ul>{evidence}</ul>
        <p><b>Suggested fix:</b> {escape(incident.get("suggested_fix") or "")}</p>
        <p class="muted">Runbook: {escape(incident.get("runbook_used") or "none")} ·
           attempts: {incident.get("attempts", 0)} · source: {escape(incident["source"])} ·
           <a href="incidents/{incident["id"]}">JSON</a></p>
      </details>"""
    return f"""
    <tr>
      <td>#{incident["id"]}</td>
      <td class="muted">{escape((incident.get("created_at") or "")[:19].replace("T", " "))}</td>
      <td><b>{escape(incident["alert_name"])}</b></td>
      <td><span class="chip" style="background:{color}">{escape(category)}</span></td>
      <td>{confidence}</td>
      <td>{details}</td>
      <td>{issue}</td>
    </tr>"""


def render_incidents_page(incidents: list[dict]) -> str:
    rows = "".join(_row(i) for i in incidents) or '<tr><td colspan="7">No incidents yet.</td></tr>'
    return f"""<!DOCTYPE html>
<html lang="en">
<head>
  <meta charset="utf-8">
  <meta http-equiv="refresh" content="15">
  <title>OpsPilot incidents</title>
  <style>
    body {{ font: 14px/1.45 system-ui, sans-serif; margin: 2rem; color: #222; }}
    table {{ border-collapse: collapse; width: 100%; }}
    th, td {{ text-align: left; padding: .55rem .6rem; border-bottom: 1px solid #e5e5e5; vertical-align: top; }}
    th {{ font-size: 12px; text-transform: uppercase; color: #666; }}
    .chip {{ color: #fff; border-radius: 999px; padding: .1rem .55rem; font-size: 12px; white-space: nowrap; }}
    .muted {{ color: #777; font-size: 12px; }}
    summary {{ cursor: pointer; }}
  </style>
</head>
<body>
  <h1>OpsPilot incidents</h1>
  <p class="muted">Diagnoses by the OpsPilot agent. Refreshes every 15 seconds.</p>
  <table>
    <tr><th>#</th><th>Created (UTC)</th><th>Alert</th><th>Root cause</th><th>Confidence</th><th>Diagnosis</th><th></th></tr>
    {rows}
  </table>
</body>
</html>"""
