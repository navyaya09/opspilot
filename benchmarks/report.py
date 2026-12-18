#!/usr/bin/env python3
"""Turn a benchmark's raw results into results.csv, summary.json and summary.md.

    python3 benchmarks/report.py benchmarks/results/<dir>

Nothing is estimated or rounded up: every number comes from runs.jsonl (and ablation.jsonl if
present). Percentiles use the nearest-rank method; with few samples p95 is close to the maximum.
"""

import csv
import json
import math
import statistics
import sys
from collections import defaultdict
from pathlib import Path


def pct(values: list[float], p: float) -> float | None:
    if not values:
        return None
    ordered = sorted(values)
    return ordered[max(0, math.ceil(p / 100 * len(ordered)) - 1)]


def stats(values: list[float]) -> dict:
    values = [v for v in values if v is not None]
    return {"n": len(values), "median": statistics.median(values) if values else None,
            "p95": pct(values, 95), "min": min(values, default=None), "max": max(values, default=None)}


def ratio(items: list[dict]) -> dict:
    correct = sum(1 for i in items if i["correct"])
    return {"correct": correct, "total": len(items), "accuracy": correct / len(items) if items else None}


def fmt_pct(r: dict) -> str:
    return f'{r["correct"]}/{r["total"]} ({r["accuracy"]:.0%})' if r["total"] else "-"


def fmt_s(v: float | None) -> str:
    return "-" if v is None else f"{v:.0f} s"


def main(results: Path) -> int:
    runs = [json.loads(l) for l in (results / "runs.jsonl").read_text().splitlines()]
    incidents = [dict(inc, run=r["run"], scenario=r["scenario"], label=r["label"]) for r in runs for inc in r["incidents"]]
    faults = [i for i in incidents if i["scenario"] != "healthy"]
    controls = [i for i in incidents if i["scenario"] == "healthy"]
    primary = [i for i in incidents if i["primary"]]
    alert_driven = [i for i in incidents if i["source"] == "alertmanager" and i["status"] == "diagnosed"]

    by_scenario = defaultdict(list)
    for i in incidents:
        by_scenario[i["scenario"]].append(i)
    runs_without_incident = [
        {"run": r["run"], "scenario": r["scenario"], "problems": r["problems"]}
        for r in runs if not any(i["primary"] for i in r["incidents"])
    ]

    usage = [i["llm_usage"] for i in incidents if i.get("llm_usage")]
    costs = [i["cost_usd"] for i in incidents if i.get("cost_usd") is not None]
    summary = {
        "runs": len(runs),
        "incidents": len(incidents),
        "accuracy_all_incidents": ratio(incidents),
        # per run: the incident for the expected alert is correct; a run without one counts as wrong
        "accuracy_per_run": ratio([
            {"correct": any(i["primary"] and i["correct"] for i in r["incidents"])} for r in runs
        ]),
        "accuracy_faults": ratio(faults),
        "accuracy_healthy_controls": ratio(controls),
        "by_scenario": {s: ratio(items) for s, items in by_scenario.items()},
        "fault_to_alert_s": stats([i["fault_to_alert_s"] for i in primary if i["scenario"] != "healthy"]),
        "alert_to_diagnosis_s": stats([i["alert_to_diagnosis_s"] for i in alert_driven]),
        "investigation_s": stats([i["investigation_s"] for i in incidents]),
        "llm_calls_per_incident": stats([u["calls"] for u in usage]),
        "prompt_tokens_per_incident": stats([u["prompt_tokens"] for u in usage]),
        "completion_tokens_per_incident": stats([u["completion_tokens"] for u in usage]),
        "cost_usd_per_incident": {"mean": statistics.mean(costs) if costs else None, **stats(costs)},
        "cost_usd_total": sum(costs),
        "errors": [{"incident": i["incident_id"], "error": i["error"]} for i in incidents if i.get("error")],
        "runs_without_expected_incident": runs_without_incident,
    }

    ablation_file = results / "ablation.jsonl"
    ablation = [json.loads(l) for l in ablation_file.read_text().splitlines()] if ablation_file.exists() else []
    if ablation:
        live = {i["incident_id"]: i for i in incidents}
        summary["ablation"] = {}
        for mode in sorted({a["mode"] for a in ablation}):
            rows = [a for a in ablation if a["mode"] == mode]
            same_live = [live[a["incident_id"]] for a in rows if a["incident_id"] in live]
            summary["ablation"][mode] = {
                "offline": ratio(rows),
                "live_with_rag_same_incidents": ratio(same_live),
                "by_scenario": {s: ratio([a for a in rows if a["scenario"] == s]) for s in sorted({a["scenario"] for a in rows})},
                "changed_vs_live": [
                    {"incident": a["incident_id"], "scenario": a["scenario"], "live": a["live_category"], "offline": a["category"]}
                    for a in rows if a["category"] != a["live_category"]
                ],
                "errors": [a["error"] for a in rows if a["error"]],
            }

    (results / "summary.json").write_text(json.dumps(summary, indent=1))

    fields = ["run", "scenario", "incident_id", "alert", "source", "primary", "expected", "category", "correct",
              "confidence", "attempts", "runbook_used", "fault_to_alert_s", "alert_to_incident_s",
              "investigation_s", "alert_to_diagnosis_s", "prompt_tokens", "completion_tokens", "cost_usd", "error"]
    with (results / "results.csv").open("w", newline="") as f:
        w = csv.DictWriter(f, fieldnames=fields)
        w.writeheader()
        for i in incidents:
            u = i.get("llm_usage") or {}
            w.writerow({k: i.get(k) for k in fields} | {"prompt_tokens": u.get("prompt_tokens"), "completion_tokens": u.get("completion_tokens")})

    md = ["| Run | Scenario | Alert | Expected | Agent's diagnosis | Confidence | Fault → alert | Alert → diagnosis | Tokens (in/out) | Cost |",
          "|----:|----------|-------|----------|-------------------|-----------:|--------------:|------------------:|----------------:|-----:|"]
    for i in incidents:
        u = i.get("llm_usage") or {}
        mark = "✅" if i["correct"] else "❌"
        md.append(
            f'| {i["run"]} | {i["label"]} | {i["alert"]}{"" if i["primary"] else " (also fired)"} | `{i["expected"]}` | '
            f'{mark} `{i["category"]}` | {i["confidence"]:.2f} | {fmt_s(i["fault_to_alert_s"])} | '
            f'{fmt_s(i["alert_to_diagnosis_s"] if i["source"] == "alertmanager" else i["investigation_s"])} | '
            f'{u.get("prompt_tokens", "-")}/{u.get("completion_tokens", "-")} | '
            f'{"-" if i.get("cost_usd") is None else f"${i["cost_usd"]:.4f}"} |'
        )
    for r in runs_without_incident:
        md.append(f'| {r["run"]} | {r["scenario"]} | - | - | ❌ no incident: {"; ".join(r["problems"])} | - | - | - | - | - |')

    s = summary
    md += ["", "| Metric | Value |", "|--------|-------|",
           f'| Runs diagnosed correctly (a run without an incident counts as wrong) | {fmt_pct(s["accuracy_per_run"])} |',
           f'| Accuracy, all diagnoses | {fmt_pct(s["accuracy_all_incidents"])} |',
           f'| Accuracy, faults only | {fmt_pct(s["accuracy_faults"])} |',
           f'| Healthy controls answered `unknown` | {fmt_pct(s["accuracy_healthy_controls"])} |',
           f'| Alert → diagnosis, median / p95 (n={s["alert_to_diagnosis_s"]["n"]}) | {fmt_s(s["alert_to_diagnosis_s"]["median"])} / {fmt_s(s["alert_to_diagnosis_s"]["p95"])} |',
           f'| Agent investigation time, median / p95 | {fmt_s(s["investigation_s"]["median"])} / {fmt_s(s["investigation_s"]["p95"])} |',
           f'| Fault → alert firing, median | {fmt_s(s["fault_to_alert_s"]["median"])} |',
           f'| LLM tokens per diagnosis, median in / out | {s["prompt_tokens_per_incident"]["median"]} / {s["completion_tokens_per_incident"]["median"]} |',
           f'| Cost per diagnosis, mean (Groq list price) | ${s["cost_usd_per_incident"]["mean"]:.4f} |' if costs else "| Cost | - |",
           f'| Total LLM cost of the benchmark | ${s["cost_usd_total"]:.4f} |']
    if ablation:
        md += ["", "| Same evidence, offline | Correct |", "|---|---|"]
        for mode, a in s["ablation"].items():
            name = {"no_rag": "Without runbooks (RAG off)", "rag": "With runbooks, replayed"}.get(mode, mode)
            md.append(f'| {name} | {fmt_pct(a["offline"])} |')
        first = next(iter(s["ablation"].values()))
        md.append(f'| Live agent with runbooks (same incidents) | {fmt_pct(first["live_with_rag_same_incidents"])} |')
    (results / "summary.md").write_text("\n".join(md) + "\n")
    print("\n".join(md))
    return 0


if __name__ == "__main__":
    if len(sys.argv) != 2:
        raise SystemExit(__doc__)
    sys.exit(main(Path(sys.argv[1])))
