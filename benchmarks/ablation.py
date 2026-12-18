#!/usr/bin/env python3
"""RAG ablation: re-run only the diagnosis step on the evidence saved by the benchmark.

    services/agent/.venv/bin/python benchmarks/ablation.py benchmarks/results/<dir> [--modes no_rag,rag]

Each saved incident contains the exact prompt the agent sent (alert, metrics, Kubernetes state,
logs, and the retrieved runbooks at the end). Modes:
  no_rag  the same prompt with the runbook section removed
  rag     the unchanged prompt, replayed offline: measures run-to-run variation of the model,
          so the no_rag difference can be read against it (optional; costs the same again)
Same model, system prompt and request settings as the live agent (app.llm.GroqLLM). No faults
are injected. Results go to <dir>/ablation.jsonl; finished items are skipped, so it can be
resumed after hitting Groq's daily limits. GROQ_API_KEY is read from .env and never printed.
"""

import argparse
import json
import sys
import time
from pathlib import Path

import httpx

ROOT = Path(__file__).resolve().parent.parent
sys.path[:0] = [str(ROOT / "services" / "agent"), str(ROOT / "scripts")]

from app.diagnosis import SYSTEM_PROMPT, DiagnosisParseError, parse_diagnosis  # noqa: E402
from app.llm import GROQ_URL, GroqLLM, add_usage, new_usage  # noqa: E402
from env_to_secret import parse_env  # noqa: E402
from run_benchmark import cost_usd  # noqa: E402  (benchmarks/ is on sys.path as the script dir)

RUNBOOK_HEADER = "\n## Runbooks"
TOKENS_PER_MINUTE = 6500  # stay under Groq's 8K TPM


class DailyLimit(RuntimeError):
    pass


def strip_runbooks(prompt: str) -> str:
    head, sep, _ = prompt.partition(RUNBOOK_HEADER)
    if not sep:
        raise ValueError("prompt has no runbook section")
    return head


def call(llm: GroqLLM, user: str, usage: dict) -> str:
    body = llm.request_body(SYSTEM_PROMPT, user)
    for attempt in range(6):
        r = llm.http.post(GROQ_URL, json=body, headers={"Authorization": f"Bearer {llm._api_key}"})
        if r.status_code == 429:
            message = r.json().get("error", {}).get("message", "") if r.content else ""
            if "per day" in message.lower() or "(tpd)" in message.lower() or "(rpd)" in message.lower():
                raise DailyLimit(message[:200])
            wait = float(r.headers.get("retry-after", 20))
            print(f"    rate limited, waiting {wait:.0f}s", flush=True)
            time.sleep(min(wait, 90))
            continue
        if r.status_code >= 500:
            time.sleep(10 * (attempt + 1))
            continue
        r.raise_for_status()
        data = r.json()
        counts = data.get("usage") or {}
        add_usage(usage, counts.get("prompt_tokens", 0), counts.get("completion_tokens", 0),
                  (counts.get("prompt_tokens_details") or {}).get("cached_tokens", 0))
        return data["choices"][0]["message"]["content"]
    raise RuntimeError("groq: too many retries")


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("results", type=Path)
    parser.add_argument("--modes", default="no_rag", help="comma-separated: no_rag, rag")
    args = parser.parse_args()
    modes = args.modes.split(",")

    runs = [json.loads(l) for l in (args.results / "runs.jsonl").read_text().splitlines()]
    expected = {inc["incident_id"]: (run["run"], run["scenario"], run["expected"]) for run in runs for inc in run["incidents"]}
    out_file = args.results / "ablation.jsonl"
    done = set()
    if out_file.exists():
        done = {(r["incident_id"], r["mode"]) for r in map(json.loads, out_file.read_text().splitlines())}

    key = parse_env(ROOT / ".env").get("GROQ_API_KEY", "")
    model = next((i["llm_usage"]["model"] for r in runs for i in r["incidents"] if i.get("llm_usage")), "openai/gpt-oss-120b")
    llm = GroqLLM(key, model, httpx.Client(timeout=90))

    todo = []
    for path in sorted((args.results / "evidence").glob("*.json")):
        incident = json.loads(path.read_text())
        if incident["id"] not in expected or not (incident.get("context") or {}).get("prompt"):
            continue
        todo += [(mode, incident, path) for mode in modes if (incident["id"], mode) not in done]
    print(f"{len(todo)} diagnoses to run ({len(done)} already done), model {model}", flush=True)

    for n, (mode, incident, path) in enumerate(todo, start=1):
        run_no, scenario, want = expected[incident["id"]]
        prompt = incident["context"]["prompt"]
        user = strip_runbooks(prompt) if mode == "no_rag" else prompt
        usage, started, error = new_usage(model), time.time(), None
        try:
            diagnosis = parse_diagnosis(call(llm, user, usage))
            category, confidence = diagnosis.root_cause_category, diagnosis.confidence
        except DailyLimit as exc:
            print(f"Groq daily limit reached ({exc}). Re-run the same command later to continue.", flush=True)
            return 3
        except (DiagnosisParseError, RuntimeError, httpx.HTTPError) as exc:
            category, confidence, error = "unknown", 0.0, f"{type(exc).__name__}: {exc}"[:300]
        record = {
            "incident_id": incident["id"], "run": run_no, "scenario": scenario, "alert": incident["alert_name"],
            "mode": mode, "expected": want, "category": category, "correct": category == want,
            "confidence": confidence, "live_category": incident.get("root_cause_category"),
            "llm_usage": usage, "cost_usd": round(cost_usd(usage), 6), "error": error, "evidence_file": path.name,
        }
        with out_file.open("a") as f:
            f.write(json.dumps(record) + "\n")
        print(f"[{n}/{len(todo)}] #{incident['id']} {scenario:<10} {mode:<6} -> {category} ({confidence:.2f}) "
              f"{'correct' if record['correct'] else 'WRONG'} | live: {record['live_category']}", flush=True)
        tokens = usage["prompt_tokens"] + usage["completion_tokens"]
        time.sleep(max(0.0, 60 * tokens / TOKENS_PER_MINUTE - (time.time() - started)))
    return 0


if __name__ == "__main__":
    sys.exit(main())
