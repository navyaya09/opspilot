"""Read-only Kubernetes access: deployment, pods, logs and events (RBAC: k8s/agent/rbac.yaml)."""

import logging
from datetime import datetime, timezone

from kubernetes import client, config
from kubernetes.client.rest import ApiException
from kubernetes.config import ConfigException

logger = logging.getLogger("agent.kube")


def _iso(value: datetime | None) -> str | None:
    return value.astimezone(timezone.utc).isoformat(timespec="seconds") if value else None


class KubeClient:
    def __init__(self, namespace: str) -> None:
        self.namespace = namespace
        self._core: client.CoreV1Api | None = None
        self._apps: client.AppsV1Api | None = None

    def _connect(self) -> None:
        """Connect lazily, so importing the app never needs a cluster."""
        if self._core is not None:
            return
        try:
            config.load_incluster_config()
        except ConfigException:
            config.load_kube_config()
        self._core = client.CoreV1Api()
        self._apps = client.AppsV1Api()

    def deployment(self, name: str) -> dict:
        self._connect()
        d = self._apps.read_namespaced_deployment(name, self.namespace)
        return {
            "name": name,
            "desired": d.spec.replicas,
            "ready": d.status.ready_replicas or 0,
            "available": d.status.available_replicas or 0,
            "selector": d.spec.selector.match_labels or {},
        }

    def pods(self, selector: dict) -> list[dict]:
        self._connect()
        label_selector = ",".join(f"{k}={v}" for k, v in selector.items())
        result = []
        for pod in self._core.list_namespaced_pod(self.namespace, label_selector=label_selector).items:
            statuses = pod.status.container_statuses or []
            main = statuses[0] if statuses else None
            last = main.last_state.terminated if main and main.last_state else None
            waiting = main.state.waiting if main and main.state else None
            result.append(
                {
                    "name": pod.metadata.name,
                    "phase": pod.status.phase,
                    "ready": bool(main and main.ready),
                    "restarts": main.restart_count if main else 0,
                    "container": main.name if main else None,
                    "waiting_reason": waiting.reason if waiting else None,
                    "last_termination": (
                        {
                            "reason": last.reason,
                            "exit_code": last.exit_code,
                            "finished_at": _iso(last.finished_at),
                        }
                        if last
                        else None
                    ),
                    "started_at": _iso(pod.status.start_time),
                }
            )
        return result

    def logs(
        self, pod: str, container: str | None, since_seconds: int, tail_lines: int, previous: bool = False
    ) -> list[str]:
        self._connect()
        try:
            text = self._core.read_namespaced_pod_log(
                pod,
                self.namespace,
                container=container,
                since_seconds=None if previous else since_seconds,
                tail_lines=tail_lines,
                previous=previous,
            )
        except ApiException as exc:
            if previous and exc.status == 400:  # no previous container instance
                return []
            raise
        return text.splitlines()

    def events(self, object_names: set[str], since: datetime) -> list[dict]:
        self._connect()
        events = []
        for e in self._core.list_namespaced_event(self.namespace).items:
            last_seen = e.last_timestamp or e.event_time or e.first_timestamp
            if e.involved_object.name not in object_names or (last_seen and last_seen < since):
                continue
            events.append(
                {
                    "type": e.type,
                    "reason": e.reason,
                    "object": f"{e.involved_object.kind.lower()}/{e.involved_object.name}",
                    "message": (e.message or "").strip()[:300],
                    "count": e.count or 1,
                    "last_seen": _iso(last_seen),
                }
            )
        # Warnings first, each group most recent first.
        events.sort(key=lambda ev: ev["last_seen"] or "", reverse=True)
        return [ev for ev in events if ev["type"] == "Warning"] + [
            ev for ev in events if ev["type"] != "Warning"
        ]
