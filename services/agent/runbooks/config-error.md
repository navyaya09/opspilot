# Startup crash from bad configuration

Category: `config_error`
Typical alerts: PodRestarting, ServiceNotReady

## Symptoms
- Containers exit seconds after starting; the last termination reason is `Error` with exit
  code 1 (not `OOMKilled`, not 137), and pods go into `CrashLoopBackOff`.
- The previous container's logs end with a startup exception and traceback, for example
  `ValueError: Unknown level`, `KeyError`, `ModuleNotFoundError`, an invalid URL or setting, or
  `Error loading ASGI app`. There are no request lines: the process never served traffic.
- Memory stays far below the limit; the process dies before it can grow.
- Usually only the pods of a new rollout crash. With a rolling update that keeps old pods until
  new ones are ready, the previous version keeps serving, so error rate and latency stay normal.

## How to confirm
1. `kubectl -n opspilot describe pod <pod>`: Last State `Terminated`, Reason `Error`, Exit Code 1.
2. Read the crash: `kubectl -n opspilot logs <pod> --previous`. The last lines name the setting
   or module that failed.
3. Compare the new pod template with the previous revision:
   `kubectl -n opspilot rollout history deployment/orders --revision=<n>`: look for changed
   environment variables, ConfigMap or Secret references, command or arguments.

## Not this runbook if
- The termination reason is `OOMKilled` (exit code 137) -> oom-crash-loop.md
- The new pod never starts because its image can't be pulled -> image-pull-failure.md
- Pods run but are not Ready because the database is unreachable -> database-unavailable.md

## Fix
- Roll back the deployment: `kubectl -n opspilot rollout undo deployment/orders`.
- Fix the invalid value in the manifest, ConfigMap or Secret, then deploy again.
- Validate configuration at startup with a clear error message, and test the manifests in CI.
