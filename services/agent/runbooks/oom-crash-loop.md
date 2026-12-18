# OOM kills and crash loops

Category: `oom_crash_loop`
Typical alerts: PodRestarting, ServiceNotReady

## Symptoms
- Container restart counts increase; the last termination reason is `OOMKilled` (exit code 137).
- Pods may show `CrashLoopBackOff` while Kubernetes waits before restarting them again.
- Before an OOM kill, resident memory climbs to the container memory limit; afterwards it drops
  back to the baseline of a fresh process.
- Logs of the previous container instance end abruptly, without a shutdown message.
- During restarts, the deployment has fewer available replicas and requests may fail.

## How to confirm
1. `kubectl -n opspilot describe pod <pod>`: look at Last State, Reason and Exit Code.
2. Compare memory just before the restart with the memory limit (256Mi for orders).
3. For exit codes other than 137, read the previous container's logs:
   `kubectl -n opspilot logs <pod> --previous`.

## Not this runbook if
- Memory grows but no container has been killed yet -> memory-leak.md
- Pods are Running but not Ready and never restart -> database-unavailable.md
- The container exits with `Error` (exit code 1) right after starting, memory far below the
  limit -> config-error.md
- The new pod never starts: `ErrImagePull` / `ImagePullBackOff` -> image-pull-failure.md

## Fix
- If memory use is legitimate, raise the memory limit in `k8s/orders.yaml`.
- If memory grows without bound, treat it as a leak (memory-leak.md) and fix the code; restarts
  only buy time.
- Crash loops with exit code 1 and a startup exception are configuration or code errors, not
  memory: see config-error.md.
