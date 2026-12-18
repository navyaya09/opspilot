"""Run an investigation through the agent's local API and print the diagnosis.

    python -m app.cli HighErrorRate [--open-issue]

Used by `make investigate ALERT=<name>` (executed inside the agent pod).
"""

import json
import sys
import urllib.error
import urllib.request


def main(argv: list[str]) -> int:
    args = [a for a in argv if not a.startswith("--")]
    if not args:
        print("usage: python -m app.cli <AlertName> [--open-issue]", file=sys.stderr)
        return 2
    body = json.dumps({"alert": args[0], "open_issue": "--open-issue" in argv}).encode()
    request = urllib.request.Request(
        "http://127.0.0.1:8080/investigate", data=body, headers={"content-type": "application/json"}
    )
    try:
        with urllib.request.urlopen(request, timeout=300) as response:
            incident = json.load(response)
    except urllib.error.HTTPError as err:
        print(f"HTTP {err.code}: {err.read().decode()}", file=sys.stderr)
        return 1

    confidence = incident.get("confidence")
    print(f'Incident #{incident["id"]}  {incident["alert_name"]}  ({incident["status"]})')
    print(f'Root cause:  {incident.get("root_cause_category")}  '
          f'({confidence:.0%} confidence, {incident.get("attempts")} attempt(s))' if confidence is not None else "")
    print(f'Summary:     {incident.get("summary") or incident.get("error")}')
    for item in incident.get("evidence") or []:
        print(f"  - {item}")
    print(f'Fix:         {incident.get("suggested_fix")}')
    print(f'Runbook:     {incident.get("runbook_used")}')
    if incident.get("github_issue_url"):
        print(f'Issue:       {incident["github_issue_url"]}')
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
