#!/usr/bin/env python3
"""Phase 5 benchmark: inject real faults into the AWS deployment and score the agent's diagnoses.

    python3 benchmarks/run_benchmark.py                 # full plan: 7 faults x 2 + 3 healthy controls
    python3 benchmarks/run_benchmark.py --repeats 1 --controls 1
    python3 benchmarks/run_benchmark.py --only errors,bad_image
    python3 benchmarks/run_benchmark.py --resume benchmarks/results/<dir>

For every run: wait until the system is healthy -> inject the fault -> wait for the expected alert
and for the agent's incident(s) -> save the incident with its full evidence -> reset -> next.
A healthy control asks the agent to investigate an alert while nothing is broken; the right answer
is "unknown". Every incident created during a run is scored against the run's ground truth.

Runs on your Mac with the standard library only; everything on the node goes through SSM
(scripts/aws-ssm.sh), the agent API is reached through the Kubernetes API proxy. Results are
appended to <dir>/runs.jsonl as each run finishes, so an interrupted benchmark can be resumed.
Fault injection never touches the agent: it diagnoses from alerts, metrics, logs and events only.
"""

import argparse
import base64
import gzip
import json
import re
import shlex
import subprocess
import sys
import time
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
NODE_SCRIPT = ROOT / "benchmarks" / "node_bench.sh"
RESULTS = ROOT / "benchmarks" / "results"

# fault -> what the agent should conclude and which alert should fire first
SCENARIOS = {
    "errors": {"label": "Error spike (50% HTTP 500)", "expected": "app_errors", "alert": "HighErrorRate", "timeout": 420},
    "latency": {"label": "High latency (+1.5 s)", "expected": "high_latency", "alert": "HighLatency", "timeout": 540},
    "db_down": {"label": "Database unreachable", "expected": "database_unavailable", "alert": "ServiceNotReady", "timeout": 480},
    "leak": {"label": "Memory leak (16 KB/request)", "expected": "memory_leak", "alert": "MemoryGrowing", "timeout": 1080, "restart": True},
    "oom": {"label": "OOM crash (2 MB/request)", "expected": "oom_crash_loop", "alert": "PodRestarting", "timeout": 420, "restart": True},
    "bad_image": {"label": "Bad deploy (image tag missing)", "expected": "image_pull_failure", "alert": "ImagePullFailing", "timeout": 420},
    "bad_config": {"label": "Bad config (invalid LOG_LEVEL)", "expected": "config_error", "alert": "PodRestarting", "timeout": 420},
}
CONTROL_ALERTS = ["HighErrorRate", "HighLatency", "PodRestarting"]
CONTROL = {"label": "Healthy control", "expected": "unknown"}

POLL_S = 15
GRACE_S = 45  # after the expected incident: collect incidents for alerts that fired alongside it
HEALTHY_TIMEOUT_S = 900
SETTLE_S = 60  # minimum quiet time after a reset before the next injection

# Groq list price for openai/gpt-oss-120b, USD per million tokens
# (https://console.groq.com/docs/model/openai/gpt-oss-120b, read 2026-12-19).
PRICE = {"input": 0.33, "cached_input": 0.17, "output": 0.71}

SESSION_EXPIRED = re.compile(
    r"expired|reauthenticate|aws login|Unable to locate credentials|InvalidClientTokenId|UnrecognizedClient", re.I
)


class SessionExpired(RuntimeError):
    pass


REDACT: dict[str, str] = {}  # the AWS account ID (in ECR image names) -> placeholder, for committed files


def redact(text: str) -> str:
    for secret, placeholder in REDACT.items():
        text = text.replace(secret, placeholder)
    return text


def save(path: Path, data: dict) -> None:
    path.write_text(redact(json.dumps(data, indent=1)))


def log(message: str) -> None:
    print(f"{datetime.now(timezone.utc):%H:%M:%S} {message}", flush=True)


def aws_env() -> dict:
    out = subprocess.run([str(ROOT / "scripts" / "aws-env.sh")], capture_output=True, text=True)
    if out.returncode != 0:
        raise SystemExit(out.stderr.strip())
    return dict(re.findall(r"^export (\w+)=(.*)$", out.stdout, re.M))


class Node:
    def __init__(self, env: dict) -> None:
        self.instance, self.region = env["AWS_INSTANCE_ID"], env["AWS_REGION"]
        self.script = NODE_SCRIPT.read_text()

    def run(self, *args: str, timeout: int = 300, retries: int = 2) -> str:
        script = f"set -- {shlex.join(args)}\n{self.script}"
        for attempt in range(retries + 1):
            proc = subprocess.run(
                [str(ROOT / "scripts" / "aws-ssm.sh"), self.instance, self.region, str(timeout)],
                input=script, capture_output=True, text=True,
            )
            if proc.returncode == 0:
                return proc.stdout
            if SESSION_EXPIRED.search(proc.stderr):
                raise SessionExpired(proc.stderr.strip()[-300:])
            if attempt < retries:
                log(f"  node command {args[0]} failed, retrying: {proc.stderr.strip()[-200:]}")
                time.sleep(10)
        raise RuntimeError(f"node command {' '.join(args)} failed: {proc.stderr.strip()[-500:]}")

    def json(self, *args: str, timeout: int = 300) -> dict:
        return json.loads(self.run(*args, timeout=timeout).strip().splitlines()[-1])

    def state(self) -> dict:
        return self.json("state", timeout=120)

    def export_incident(self, incident_id: int) -> dict:
        chunks, parts, i = 1, [], 0
        while i < chunks:
            header, data = self.run("export", str(incident_id), str(i), timeout=120).strip().split("\n", 1)
            chunks = int(header.split()[1])
            parts.append(data.strip())
            i += 1
        return json.loads(gzip.decompress(base64.b64decode("".join(parts))))


def iso_to_epoch(value: str | None) -> float | None:
    if not value:
        return None
    return datetime.fromisoformat(value.replace("Z", "+00:00")).timestamp()


def cost_usd(usage: dict | None) -> float | None:
    if not usage:
        return None
    cached = usage.get("cached_prompt_tokens", 0)
    return (
        (usage.get("prompt_tokens", 0) - cached) * PRICE["input"]
        + cached * PRICE["cached_input"]
        + usage.get("completion_tokens", 0) * PRICE["output"]
    ) / 1e6


def wait_healthy(node: Node, reset_at: float | None) -> dict:
    deadline = time.time() + HEALTHY_TIMEOUT_S
    streak, last_problems = 0, None
    while time.time() < deadline:
        state = node.state()
        settled = reset_at is None or state["node_time"] - reset_at >= SETTLE_S
        if state["healthy"] and settled:
            streak += 1
            if streak >= 2:
                return state
        else:
            streak = 0
            if state["problems"] != last_problems and state["problems"]:
                log("  waiting for healthy: " + "; ".join(state["problems"])[:300])
                last_problems = state["problems"]
        time.sleep(POLL_S)
    raise RuntimeError("system did not become healthy: " + "; ".join(last_problems or []))


def summarize_incident(incident: dict, expected: str, primary_alert: str | None, injected_at: float | None) -> dict:
    ctx = incident.get("context") or {}
    usage = ctx.get("llm_usage")
    starts = iso_to_epoch(incident.get("starts_at"))
    created = iso_to_epoch(incident.get("created_at"))
    completed = iso_to_epoch(incident.get("completed_at"))
    return {
        "incident_id": incident["id"],
        "alert": incident["alert_name"],
        "source": incident["source"],
        "primary": incident["alert_name"] == primary_alert,
        "status": incident["status"],
        "category": incident.get("root_cause_category"),
        "expected": expected,
        "correct": incident.get("root_cause_category") == expected,
        "confidence": incident.get("confidence"),
        "attempts": incident.get("attempts"),
        "runbook_used": incident.get("runbook_used"),
        "runbooks_retrieved": ctx.get("runbooks"),
        "alert_firing_at": incident.get("starts_at"),
        "fault_to_alert_s": round(starts - injected_at, 1) if starts and injected_at else None,
        "alert_to_incident_s": round(created - starts, 1) if created and starts else None,
        "investigation_s": round(completed - created, 1) if completed and created else None,
        "alert_to_diagnosis_s": round(completed - starts, 1) if completed and starts else None,
        "llm_usage": usage,
        "cost_usd": round(cost_usd(usage), 6) if usage else None,
        "summary": incident.get("summary"),
        "error": incident.get("error"),
    }


def run_fault(node: Node, run_no: int, fault: str, baseline_id: int, outdir: Path) -> dict:
    spec = SCENARIOS[fault]
    injected = node.json("inject", fault)
    injected_at = injected["injected_at"]
    log(f"  injected {fault}; waiting up to {spec['timeout']}s for {spec['alert']} and the agent's diagnosis")
    deadline, primary_done_at, seen_alerts, problems = time.time() + spec["timeout"], None, set(), []
    incidents: dict[int, dict] = {}
    while time.time() < deadline:
        time.sleep(POLL_S)
        state = node.state()
        for a in state["alerts"]:
            key = (a["name"], a["state"])
            if key not in seen_alerts:
                seen_alerts.add(key)
                log(f"  alert {a['name']} {a['state']} (active since {a['active_at']})")
        for i in state["incidents"]:
            if i["id"] > baseline_id:
                if i["id"] not in incidents or incidents[i["id"]]["status"] != i["status"]:
                    log(f"  incident #{i['id']} {i['alert_name']} {i['status']} {i.get('root_cause_category') or ''}")
                incidents[i["id"]] = i
        done = [i for i in incidents.values() if i["alert_name"] == spec["alert"] and i["status"] != "investigating"]
        if done and primary_done_at is None:
            primary_done_at = time.time()
        pending = [i for i in incidents.values() if i["status"] == "investigating"]
        if primary_done_at and time.time() - primary_done_at >= GRACE_S and not pending:
            break
    else:
        problems.append(f"timeout after {spec['timeout']}s: expected {spec['alert']} incident not diagnosed")
        log("  " + problems[-1])

    results = []
    for incident_id in sorted(incidents):
        full = node.export_incident(incident_id)
        save(outdir / "evidence" / f"run{run_no:02d}-{fault}-incident{incident_id}.json", full)
        results.append(summarize_incident(full, spec["expected"], spec["alert"], injected_at))
    return {"injected_at": injected_at, "incidents": results, "alerts_seen": sorted(seen_alerts), "problems": problems}


def run_control(node: Node, run_no: int, alert: str, outdir: Path) -> dict:
    log(f"  healthy control: asking the agent to investigate {alert}")
    answer = node.json("investigate", alert, timeout=300)
    full = node.export_incident(answer["id"])
    save(outdir / "evidence" / f"run{run_no:02d}-control-incident{answer['id']}.json", full)
    result = summarize_incident(full, CONTROL["expected"], alert, None)
    result["primary"] = True
    return {"injected_at": None, "requested_at": answer["requested_at"], "incidents": [result], "problems": []}


def plan(faults: list[str], repeats: int, controls: int) -> list[tuple[str, str]]:
    """[(kind, name)]: controls spread between the fault rounds."""
    rounds = [[("fault", f) for f in faults] for _ in range(repeats)]
    control_items = [("control", CONTROL_ALERTS[i % len(CONTROL_ALERTS)]) for i in range(controls)]
    out: list[tuple[str, str]] = []
    for i in range(max(len(rounds), len(control_items))):
        if i < len(control_items):
            out.append(control_items[i])
        if i < len(rounds):
            out += rounds[i]
    return out


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--repeats", type=int, default=2)
    parser.add_argument("--controls", type=int, default=3)
    parser.add_argument("--only", help="comma-separated faults (default: all)")
    parser.add_argument("--resume", type=Path, help="results directory of an interrupted benchmark")
    parser.add_argument("--keep-traffic", action="store_true", help="don't stop background traffic at the end")
    args = parser.parse_args()

    faults = args.only.split(",") if args.only else list(SCENARIOS)
    unknown = set(faults) - set(SCENARIOS)
    if unknown:
        raise SystemExit(f"unknown faults: {sorted(unknown)}")
    items = plan(faults, args.repeats, args.controls)

    outdir = args.resume or RESULTS / datetime.now(timezone.utc).strftime("%Y%m%dT%H%MZ")
    (outdir / "evidence").mkdir(parents=True, exist_ok=True)
    runs_file = outdir / "runs.jsonl"
    done = {json.loads(l)["run"] for l in runs_file.read_text().splitlines()} if runs_file.exists() else set()
    meta = outdir / "meta.json"
    env = aws_env()
    REDACT[env["ECR_REGISTRY"].split(".", 1)[0]] = "<account-id>"
    if not meta.exists():
        meta.write_text(json.dumps({"started": datetime.now(timezone.utc).isoformat(), "plan": items,
                                    "region": env["AWS_REGION"], "price_usd_per_mtok": PRICE}, indent=1))
    log(f"results: {outdir.relative_to(ROOT)} ({len(items)} runs, {len(done)} already done)")

    node = Node(env)
    reset_at = None
    try:
        log("starting background traffic on the node")
        subprocess.run([str(ROOT / "scripts" / "aws-ops.sh"), "traffic", "21600"], check=True, capture_output=True)
        for run_no, (kind, name) in enumerate(items, start=1):
            if run_no in done:
                continue
            label = SCENARIOS[name]["label"] if kind == "fault" else f"{CONTROL['label']} ({name})"
            log(f"run {run_no}/{len(items)}: {label}")
            state = wait_healthy(node, reset_at)
            baseline_id = max([i["id"] for i in state["incidents"]] or [0])
            started = time.time()
            if kind == "fault":
                result = run_fault(node, run_no, name, baseline_id, outdir)
            else:
                result = run_control(node, run_no, name, outdir)
            reset = node.json("reset", "restart" if kind == "fault" and SCENARIOS[name].get("restart") else "", timeout=700)
            reset_at = reset["reset_at"]
            record = {
                "run": run_no,
                "kind": kind,
                "scenario": name if kind == "fault" else "healthy",
                "label": label,
                "expected": SCENARIOS[name]["expected"] if kind == "fault" else CONTROL["expected"],
                "expected_alert": SCENARIOS[name]["alert"] if kind == "fault" else name,
                "wall_s": round(time.time() - started, 1),
                **result,
            }
            with runs_file.open("a") as f:
                f.write(redact(json.dumps(record)) + "\n")
            for inc in result["incidents"]:
                verdict = "correct" if inc["correct"] else "WRONG"
                log(f"  -> #{inc['incident_id']} {inc['alert']}: {inc['category']} ({inc['confidence']}) {verdict}, "
                    f"alert->diagnosis {inc['alert_to_diagnosis_s']}s, {inc['llm_usage'] and inc['llm_usage'].get('calls')} LLM call(s)")
            if not result["incidents"]:
                log("  -> no incident")
    except SessionExpired as exc:
        log(f"AWS session expired ({exc}). Run: aws login --region ap-south-1, then resume with "
            f"--resume {outdir.relative_to(ROOT)}")
        return 3
    finally:
        try:
            log("final reset: clearing faults")
            node.json("reset", "", timeout=700)
            if not args.keep_traffic:
                subprocess.run([str(ROOT / "scripts" / "aws-ops.sh"), "traffic-stop"], check=False, capture_output=True)
                log("background traffic stopped")
        except SessionExpired:
            log("could not reset: AWS session expired. After aws login run: make aws-chaos-reset aws-traffic-stop")
        except Exception as exc:  # noqa: BLE001
            log(f"final reset failed: {exc}")
    log(f"done. Next: make bench-report RESULTS={outdir.relative_to(ROOT)}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
