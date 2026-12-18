# Memory leak

Category: `memory_leak`
Typical alerts: MemoryGrowing

## Symptoms
- Resident memory (`process_resident_memory_bytes`) of a running process grows steadily, often in
  step with request volume, instead of levelling off after warm-up.
- The pods have not been killed yet: restart counts are still zero and there is no OOMKilled
  termination. Memory is heading towards the container memory limit.
- Errors and latency are usually still normal at this stage.

## How to confirm
1. Look at the `memory_per_pod` trend: a steady upward slope across all replicas that serve
   traffic points at a leak in the request path.
2. Compare the growth rate with the request rate; growth per request suggests objects retained
   per request (caches without eviction, global lists, unclosed resources).
3. Estimate the time to the memory limit: (limit - current) / growth rate.

## Not this runbook if
- Containers were already OOMKilled and restarted -> oom-crash-loop.md

## Fix
- Short term: restart the deployment to reclaim memory before pods are OOM-killed:
  `kubectl -n opspilot rollout restart deployment/orders`.
- Find what is retained (heap profiler such as tracemalloc or memray) and fix the code.
- Add a memory regression test and keep the memory limit so a leak can't affect the node.
