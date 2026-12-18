"""Renders the gathered evidence as the plain-text prompt the LLM diagnoses from."""

RUNBOOK_CHARS = 1800
_HIDDEN_LABELS = {"alertname", "prometheus", "team"}


def _pod_line(pod: dict) -> str:
    parts = [f'pod {pod["name"]}: {pod["phase"]}, ready={pod["ready"]}, restarts={pod["restarts"]}']
    if pod.get("waiting_reason"):
        parts.append(f'waiting: {pod["waiting_reason"]}')
    last = pod.get("last_termination")
    if last:
        parts.append(
            f'last termination: {last["reason"]} (exit code {last["exit_code"]}) at {last["finished_at"]}'
        )
    return ", ".join(parts)


def build_user_prompt(state: dict, namespace: str) -> str:
    out: list[str] = []

    labels = {k: v for k, v in state.get("labels", {}).items() if k not in _HIDDEN_LABELS}
    out += [
        "## Alert",
        f'name: {state["name"]}',
        f'firing since: {state["starts_at"]}',
        f'labels: {", ".join(f"{k}={v}" for k, v in sorted(labels.items())) or "none"}',
    ]
    for key in ("summary", "description"):
        if state.get("annotations", {}).get(key):
            out.append(f'{key}: {state["annotations"][key]}')
    out += [
        f'target: deployment "{state["target"]}" in namespace "{namespace}"',
        f'evidence window: from {state["window_minutes"]} minutes before the alert until now',
        "",
        "## Metrics (user traffic only; trend runs oldest -> newest)",
    ]
    for name, metric in state.get("metrics", {}).items():
        out.append(f'{name} ({metric["description"]}):')
        out += [f"  - {line}" for line in metric["lines"]]

    out += ["", "## Kubernetes"]
    k8s = state.get("k8s", {})
    if "error" in k8s:
        out.append(k8s["error"])
    else:
        d = k8s.get("deployment", {})
        if d:
            out.append(f'deployment {d["name"]}: {d["available"]}/{d["desired"]} available, {d["ready"]} ready')
        out += [_pod_line(p) for p in k8s.get("pods", [])]
        events = k8s.get("events", [])
        out.append("events (warnings first, newest first):" if events else "events: none in window")
        out += [
            f'  - {e["type"]} {e["reason"]} {e["object"]} (x{e["count"]}, last {e["last_seen"]}): {e["message"]}'
            for e in events
        ]

    out += ["", "## Logs (errors first; successful probe and scrape requests omitted)"]
    logs = state.get("logs", {})
    if "error" in logs:
        out.append(logs["error"])
    else:
        out.append(f'{logs.get("lines", 0)} log lines from pods: {", ".join(logs.get("pods", [])) or "none"}')
        if logs.get("status_counts"):
            counts = ", ".join(f"{status}: {n}" for status, n in logs["status_counts"].items())
            out.append(f"request status counts: {counts}")
        if logs.get("top_messages"):
            out.append("most frequent messages:")
            out += [f"  - {m}" for m in logs["top_messages"]]
        if logs.get("error_samples"):
            out.append("error and warning lines (newest last):")
            out += [f"  {line}" for line in logs["error_samples"]]
        if logs.get("recent"):
            out.append("other recent lines:")
            out += [f"  {line}" for line in logs["recent"]]

    out += ["", "## Runbooks (retrieved by relevance)"]
    if not state.get("runbooks"):
        out.append("none matched")
    for rb in state.get("runbooks", []):
        text = rb["text"] if len(rb["text"]) <= RUNBOOK_CHARS else rb["text"][:RUNBOOK_CHARS] + "\n[...]"
        out += [f'### {rb["name"]} (relevance {rb["score"]})', text]

    return "\n".join(out)
