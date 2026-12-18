# High latency

Category: `high_latency`
Typical alerts: HighLatency

## Symptoms
- p95 request latency above 1 second, often across all routes at once.
- Requests still succeed (HTTP 200/201); the 5xx share is low.
- Request log lines show large `duration_ms` values.
- No OOMKilled containers, no restarts, readiness probes pass, no database connection errors.

## How to confirm
1. Check `p95_latency`: when did it rise, and is it every route or one route?
2. Compare with request volume: did traffic increase (saturation) or stay flat (slow dependency
   or slow code)?
3. Look at CPU throttling and the number of ready replicas; fewer replicas means more load each.
4. If only database-backed routes are slow, look for slow queries or lock contention.

## Not this runbook if
- Latency is high because requests time out against an unreachable database
  -> database-unavailable.md
- Memory is climbing steadily at the same time -> memory-leak.md

## Fix
- Scale out: `kubectl -n opspilot scale deployment/orders --replicas=4`.
- Find the slow dependency or code path (traces, slow query log) and fix it; add timeouts.
- If a recent deployment introduced the slowdown, roll it back.
