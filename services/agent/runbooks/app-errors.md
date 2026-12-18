# Application errors (HTTP 500)

Category: `app_errors`
Typical alerts: HighErrorRate

## Symptoms
- A rising share of requests answered with HTTP status 500 (internal server error).
- `unhandled error` log lines with an exception type, for example `RuntimeError`, `ValueError`,
  `KeyError` or a traceback.
- Pods are Running and Ready, restart counts are flat, readiness probes pass.
- The database is reachable: no `database error` or `readiness check failed` lines, no 503s.
- Latency is normal; memory is stable.

## How to confirm
1. Compare `requests_by_status`: 500s grow while 503s stay at zero.
2. Group the `unhandled error` lines by exception and route; one dominant exception usually
   points at the faulty code path or bad input.
3. Check whether the errors started with a deployment (new ReplicaSet in the events).

## Not this runbook if
- Responses are 503 with `database unavailable` -> database-unavailable.md
- Containers restart or show OOMKilled -> oom-crash-loop.md
- Requests are slow but succeed -> high-latency.md

## Fix
- Roll back the last deployment if the errors started with it:
  `kubectl -n opspilot rollout undo deployment/orders`.
- Otherwise fix the failing code path shown in the exception and add a regression test.
- While investigating, keep users informed and watch the error rate return below 5%.
