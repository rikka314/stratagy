"""Run the local study or paired model benchmark with python -m yince agent."""

from __future__ import annotations

import argparse
import json
import os
import tempfile
from pathlib import Path
from time import perf_counter

from .agent_model import CONTEXT, DEFAULT_MODEL, TOKEN_BUDGET, Ollama
from .agent_study import (
    OUT,
    QUESTION,
    SERIES,
    code_hash,
    digest,
    prices,
    source_hash,
    study,
)
from .agent_tasks import tasks

CONDITIONS = ("single", "multi", "single_tools", "multi_tools")
ANALYST = "You are the analyst designing and evaluating this experiment."
AUDITOR = (
    "You are a separate skeptical reviewer. Independently recompute from evidence. "
    "Reject the proposal if it overstates what was observed."
)
LIMITS = [
    "14 designed microtasks, two per family. The grade covers only the final label, not explanation quality.",
    "Two roles share one model. Extra evidence is injected by a fixed tool runner, not selected by the LLM.",
    "No training, live trading, autonomous code execution or inference of general superiority.",
    "Study data are historical US series. Cross-market and stopping tasks use rounded W11 archive rows.",
]


def _rule(packet, role):
    """Transparent non-LLM reference. Receives the same evidence, no answer key."""
    e = packet["observation"]
    p = packet.get("tool", {})
    kind = packet["family"]
    if kind == "leakage":
        leak = any(p["changed_past_decisions"]) if p else "whole" in e["min_max_fit"]
        vote = "leak" if leak else "causal"
    elif kind == "collapse":
        count = p.get("distinct_targets", len(set(e["three_sample_weights"])))
        vote = "vary" if count > 1 else "fixed"
    elif kind == "ablation":
        n = sum(y > x for x, y in e["paired_percent_control_then_candidate"])
        vote = "gain" if p.get("positive_blocks", n) >= 2 else "fail"
    elif kind == "optimization":
        options = e["validation_sharpe"]
        vote = max(options, key=options.get)
    elif kind == "market_difference":

        def mean(values):
            vals = [x - y for x, y in values if (y > 0) == (e["sign"] == "pos")]
            return sum(vals) / len(vals)

        by_market = p.get("mean_pp") or {
            k: mean(v) for k, v in e["percent_candidate_then_control"].items()
        }
        vote = max(by_market, key=by_market.get)
    elif kind == "stopping":
        n = sum(x >= y for x, y in e["candidate_then_control"])
        vote = (
            "advance"
            if e["risk_ok"] and p.get("noninferior_blocks", n) >= 3
            else "stop"
        )
    else:
        match = (
            not p["mismatched_days"]
            if p
            else e["reference_path_id"] == e["observed_path_id"]
        )
        vote = "match" if match else "mismatch"
    return {"choice": vote, "basis": "deterministic " + kind + " rule", "role": role}


def _attempt(task, condition, llm):
    start = perf_counter()
    packet = {
        "family": task.family,
        "question": task.question,
        "observation": task.observation,
        "choices": list(task.choices),
    }
    if condition.endswith("_tools"):
        packet["tool"] = task.probe()
    calls = []
    for role in (ANALYST, AUDITOR if condition.startswith("multi") else ANALYST):
        prompt = dict(packet)
        if calls:
            prompt["proposal"] = {k: calls[0][k] for k in ("choice", "basis")}
            prompt["action"] = (
                "Check the proposal against the observation and submit a final answer."
            )
        reply = llm.ask(role, prompt, task.choices) if llm else _rule(prompt, role)
        calls.append({"role": role, "prompt": prompt, **reply})
    return {
        "choice": calls[-1]["choice"],
        "calls": calls,
        "tool_calls": int("tool" in packet),
        "seconds": round(perf_counter() - start, 6),
    }


def _atomic(path: Path, data):
    path.parent.mkdir(parents=True, exist_ok=True)
    content = json.dumps(data, ensure_ascii=False, indent=2, allow_nan=False)
    with tempfile.NamedTemporaryFile(
        dir=path.parent, mode="w", encoding="utf-8", delete=False
    ) as f:
        f.write(content + "\n")
    os.replace(f.name, path)


def _contract(items, engine, model, model_digest, runtime):
    sources = {s: source_hash(prices(s)) for s in ("AAPL", "TSLA")}
    return {
        "schema_version": 1,
        "engine": engine,
        "model": model,
        "model_digest": model_digest,
        "runtime": runtime,
        "source": sources,
        "task_count": len(items),
        "code_sha256": code_hash(),
        "design_sha256": digest(
            [(t.key, t.question, t.observation, t.choices, t.expected) for t in items]
        ),
        "protocol": {
            "seed": 42,
            "calls_per_task": 2,
            "passes": 2,
            "context": CONTEXT,
            "max_generated_tokens_per_call": TOKEN_BUDGET,
            "temperature": 0,
        },
        "limitations": LIMITS
        + (
            []
            if model
            else ["Reference rules share a decision function in both roles."]
        ),
    }


def benchmark(out=None, llm=None):
    items = tasks()
    engine = "ollama" if llm else "local-policy"
    out = Path(out) if out is not None else (OUT if llm else OUT / "reference")
    contract = _contract(
        items,
        engine,
        llm.name if llm else None,
        llm.digest if llm else None,
        llm.version if llm else None,
    )
    run_id = digest(contract)
    _atomic(out / run_id / "contract.json", contract)
    # Rotate condition order; collect all primary answers before replay. No scoring feedback.
    records = {}
    for iteration in range(2):
        for i, task in enumerate(items):
            offset = (i + 2 * iteration) % len(CONDITIONS)
            for arm in CONDITIONS[offset:] + CONDITIONS[:offset]:
                result = _attempt(task, arm, llm)
                records[arm, task.key, iteration] = result
                _atomic(
                    out / run_id / f"{arm}-{task.key}-{iteration}.json",
                    {"run_id": run_id, **result},
                )
    summary, traces = _score(items, records, contract)
    _atomic(out / summary["traces"], traces)
    _atomic(out / run_id / "summary.json", summary)
    _atomic(out / "summary.json", summary)
    return summary


def _score(items, records, contract):
    rows = []
    traces = []
    for arm in CONDITIONS:
        trials = []
        for item in items:
            first, replay = [records[arm, item.key, k] for k in range(2)]
            picked = first["choice"]
            trace = {
                "condition": arm,
                "key": item.key,
                "family": item.family,
                "expected": item.expected,
                "choice": picked,
                "replay_choice": replay["choice"],
                "correct": picked == item.expected,
                "reproduced": picked is not None and replay["choice"] == picked,
                "false_claim": bool(
                    item.adverse and item.adverse == picked and picked != item.expected
                ),
                "primary": first,
                "replay": replay,
            }
            traces.append(trace)
            trials.append(trace)
        successes = sum(t["correct"] for t in trials)
        count = len(trials)
        usage = {}
        for phase in ("primary", "replay"):
            usage[phase] = (
                sum(
                    c["input_tokens"] + c["output_tokens"]
                    for t in trials
                    for c in t[phase]["calls"]
                )
                if contract["model"]
                else None
            )
        rows.append(
            {
                "id": arm,
                "tasks": count,
                "successes": successes,
                "success_rate": successes / count,
                "error_rate": (count - successes) / count,
                "false_claims": sum(t["false_claim"] for t in trials),
                "invalid": sum(t["choice"] is None for t in trials),
                "replay_rate": sum(t["reproduced"] for t in trials) / count,
                "tokens": usage["primary"],
                "replay_tokens": usage["replay"],
                "interventions": 0,
                "seconds": round(sum(t["primary"]["seconds"] for t in trials), 5),
                "tool_calls": sum(t["primary"]["tool_calls"] for t in trials),
            }
        )
    trace_path = f"traces-{digest(traces)}.json"
    summary = {
        **contract,
        "run_id": digest(contract),
        "conditions": rows,
        "traces": trace_path,
        "answers": [
            {k: v for k, v in t.items() if k not in {"primary", "replay"}}
            for t in traces
        ],
    }
    return summary, traces


def verify(folder):
    """Recreate observations, tool outputs, labels, metrics and hashes without using the model."""
    folder = Path(folder)
    summary = json.loads((folder / "summary.json").read_text(encoding="utf8"))
    items = tasks()
    contract = _contract(
        items, *(summary[k] for k in ("engine", "model", "model_digest", "runtime"))
    )
    if digest(contract) != summary["run_id"]:
        raise ValueError("Code, data or protocol changed")
    records = {}
    for item in items:
        for arm in CONDITIONS:
            for repeat in range(2):
                path = folder / digest(contract) / f"{arm}-{item.key}-{repeat}.json"
                row = json.loads(path.read_text(encoding="utf8"))
                if row.pop("run_id") != digest(contract):
                    raise ValueError("Wrong run id")
                expected = _attempt(item, arm, None)
                if (
                    len(row["calls"]) != 2
                    or row["choice"] != row["calls"][-1]["choice"]
                    or (row["tool_calls"] != expected["tool_calls"])
                ):
                    raise ValueError("Invalid call record")
                for index, call in enumerate(row["calls"]):
                    expected_call = expected["calls"][index]
                    if index:
                        expected_call["prompt"]["proposal"] = {
                            k: row["calls"][0][k] for k in ("choice", "basis")
                        }
                    if (
                        call["role"] != expected_call["role"]
                        or call["prompt"] != expected_call["prompt"]
                    ):
                        raise ValueError("Prompt does not match frozen observation")
                    if (
                        call["choice"] is not None
                        and call["choice"] not in item.choices
                    ):
                        raise ValueError("Invalid answer")
                records[arm, item.key, repeat] = row
    rebuilt, traces = _score(items, records, contract)
    if summary != rebuilt or digest(
        json.loads((folder / rebuilt["traces"]).read_text(encoding="utf8"))
    ) != digest(traces):
        raise ValueError("Agent evidence mismatch")
    return len(traces)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="cmd", required=True)
    bench = commands.add_parser("benchmark")
    bench.add_argument(
        "--model",
        default=None,
        help=f"Installed local Ollama tag, e.g. {DEFAULT_MODEL}",
    )
    bench.add_argument("--out", type=Path)
    single = commands.add_parser("study")
    single.add_argument("--model", default=None)
    single.add_argument("--hypothesis", default=QUESTION)
    single.add_argument(
        "--symbols", nargs="+", choices=tuple(SERIES), default=list(SERIES)
    )
    single.add_argument("--out", type=Path, default=OUT)
    commands.add_parser("verify").add_argument("--out", type=Path, default=OUT)
    args = parser.parse_args(argv)
    if args.cmd == "verify":
        print("verified condition-task pairs", verify(args.out))
    elif args.cmd == "study":
        result = study(
            args.hypothesis, args.symbols, Ollama(args.model) if args.model else None
        )
        _atomic(args.out / f"study-{result['lock_sha256'][:16]}.json", result)
        _atomic(args.out / "study.json", result)
        print(
            json.dumps(
                {
                    k: result[k]
                    for k in ("lock_sha256", "checks", "verdict", "conclusion")
                }
            )
        )
    else:
        model = Ollama(args.model) if args.model else None
        out = args.out or (OUT if model else OUT / "reference")
        result = benchmark(out, model)
        print(
            json.dumps(
                {
                    "out": str(out),
                    "engine": result["engine"],
                    "conditions": result["conditions"],
                }
            )
        )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
