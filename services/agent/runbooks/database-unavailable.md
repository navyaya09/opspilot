# Database unavailable

Category: `database_unavailable`
Typical alerts: ServiceNotReady, HighErrorRate

## Symptoms
- Requests answered with HTTP 503 `database unavailable`.
- Log lines `database error` and `readiness check failed` with connection errors such as
  `psycopg.OperationalError`, `connection refused`, `could not connect to server`, `timeout`.
- Readiness probes fail (`Readiness probe failed: HTTP probe failed with statuscode: 503`), so
  pods are Running but not Ready and the deployment has fewer available replicas than desired.
- Liveness probes still pass, so containers are not restarted.

## How to confirm
1. Check the Postgres pod: `kubectl -n opspilot get pods -l app.kubernetes.io/name=postgres`.
   Is it Running and Ready? Was it restarted or rescheduled?
2. Check the `postgres` Service and its endpoints.
3. Look for credential or connection-limit errors (`password authentication failed`,
   `too many connections`) in the application and database logs.

## Not this runbook if
- Errors are HTTP 500 with application exceptions and the database is reachable
  -> app-errors.md
- Containers are restarting or OOMKilled -> oom-crash-loop.md

## Fix
- Restore the database: restart or reschedule the Postgres pod, fix its volume, or fix the
  credentials in the `opspilot-secrets` Secret.
- The orders service recovers by itself once the database answers: readiness passes again and
  the pods rejoin the Service.
- Long term: run Postgres with a replica, and add connection retries with backoff.
