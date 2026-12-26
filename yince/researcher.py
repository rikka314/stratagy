"""Bounded local research loop. Run via python -m yince.researcher."""

from __future__ import annotations

import argparse
import csv
import hashlib
import json
import os
from pathlib import Path
from time import perf_counter

import numpy as np
import pandas as pd

from .agent_model import DEFAULT_MODEL, TOKEN_BUDGET, Ollama
from .agent_study import (
    FEE,
    ROOT,
    SERIES,
    TEST,
    VALIDATION,
    WINDOWS,
    code_hash,
    digest,
    drawdown,
    execute,
    plan,
    review,
    sharpe,
    signal,
    source_hash,
)

OUTPUT = ROOT / "model-test" / "outputs" / "yince" / "researcher"
QUESTION = "在高波动率市场中，使用动态风险预算能否提高动量策略的样本外风险调整收益？"
STRATEGIES = {
    f"{style}_{k}": (k, adj)
    for style, adj in (("full", 1.0), ("mild", 0.5))
    for k in WINDOWS
}
PROBES = ("cost_stress", "per_stock", "time_split")
CALLS = 8
TRIALS = 3


def _load(count):
    """Stop iterating at the validation mark until the test lock has been written."""
    frames = {}
    for ticker, name in SERIES.items():
        rows = []
        with (ROOT / "data" / f"{name}_daily.csv").open(
            encoding="utf-8-sig", newline=""
        ) as stream:
            for row in csv.DictReader(stream):
                if row["date"] >= "2018-11-01":
                    rows.append((row["date"], float(row["open"]), float(row["close"])))
                    if len(rows) == count:
                        break
        frame = pd.DataFrame(rows, columns=["date", "open", "close"])
        x = frame[["open", "close"]].to_numpy()
        if (
            len(rows) != count
            or frame.date.duplicated().any()
            or not frame.date.is_monotonic_increasing
            or frame.date.iloc[-1] > "2022-05-31"
            or (x <= 0).any()
            or not np.isfinite(x).all()
        ):
            raise ValueError(f"Invalid historical sample for {ticker}")
        if frames and not frame.date.equals(next(iter(frames.values())).date):
            raise ValueError("Unpaired study dates")
        frames[ticker] = frame
    return frames


def _weights(frame, family, name):
    k, strength = STRATEGIES[name]
    active, high, risk = signal(frame, family, k)
    return active, active * (1 - strength * (1 - risk)), high


def _account(frame, w, start, end, fee):
    # Independent scalar reconstruction catches shifts, missing entry/exit costs and turnover errors.
    net, turnover = execute(frame, w, start, end, fee)
    prices = frame.open.to_numpy()
    expected = []
    previous = 0.0
    for t in range(start, end):
        trade = abs(w[t] - previous) + (w[t] if t == end - 1 else 0.0)
        expected.append(
            w[t] * (prices[t + 2] - prices[t + 1]) / prices[t + 1] - trade * fee
        )
        previous = w[t]
    if not np.allclose(net, expected, rtol=0.0, atol=1e-12):
        raise ValueError("Independent P&L check failed")
    return net, float(turnover.sum())


def _block(frames, family, name, interval, fee=FEE):
    start, end = interval
    stocks = {}
    base_dd = []
    sized_dd = []
    for symbol, f in frames.items():
        base, sized, high = _weights(f.iloc[:end], family, name)
        cut = (start + end) // 2
        prefix = _weights(f.iloc[:cut], family, name)
        for x, p in zip((base, sized, high), prefix):
            if not np.allclose(p[start:], x[start:cut], rtol=0.0, atol=1e-12):
                raise ValueError("Future rows changed historical decisions")
        mask = high[start:end]
        b, bcost = _account(f, base, start, end, fee)
        a, acost = _account(f, sized, start, end, fee)
        sb, sa = sharpe(b[mask]), sharpe(a[mask])
        base_dd.append(drawdown(b))
        sized_dd.append(drawdown(a))
        stocks[symbol] = {
            "affected": int((sized[start:end] != base[start:end]).sum()),
            "high_vol_days": int(mask.sum()),
            "baseline_sharpe": sb,
            "sized_sharpe": sa,
            "delta": sa - sb if sa is not None and sb is not None else None,
            "base_cost": bcost * fee,
            "sized_cost": acost * fee,
            "base_drawdown": base_dd[-1],
            "sized_drawdown": sized_dd[-1],
            "path_sha256": digest([b.round(12).tolist(), a.round(12).tolist()]),
        }
    diffs = [s["delta"] for s in stocks.values()]
    dates = next(iter(frames.values())).date
    return {
        "first_signal": dates.iloc[start],
        "last_mark": dates.iloc[end + 1],
        "delta": float(np.mean(diffs)) if None not in diffs else None,
        "dd_ok": min(sized_dd) >= min(base_dd),
        "stocks": stocks,
        "affected": sum(row["affected"] for row in stocks.values()),
    }


def _brief(block):
    delta = block["delta"]
    return {
        "delta": round(delta, 6) if delta is not None else None,
        "affected": block["affected"],
        "dd_ok": block["dd_ok"],
    }


def _best(trials):
    eligible = [
        k for k, v in trials.items() if v["delta"] is not None and v["affected"] >= 12
    ]
    return max(eligible, key=lambda k: trials[k]["delta"], default=None)


def _diagnose(tool, family, name, trials, frames):
    if tool == "per_stock":
        return {
            s: {"affected": v["affected"], "delta": v["delta"]}
            for s, v in trials[name]["stocks"].items()
        }
    if tool == "cost_stress":
        return _brief(_block(frames, family, name, VALIDATION, FEE * 4))
    if tool == "time_split":
        return [
            _brief(_block(frames, family, name, window))
            for window in ((340, 434), (436, 530))
        ]
    raise ValueError("Unknown diagnostic")


def _store(path, value):
    """Immutable events. An interrupted test claim is intentionally never retried."""
    payload = json.dumps(value, ensure_ascii=False, allow_nan=False, indent=2)
    with path.open("x", encoding="utf8") as stream:
        stream.write(payload + "\n")
        stream.flush()
        os.fsync(stream.fileno())


def _choose(model, prompt, choices):
    try:
        answer = model.ask(
            "Choose the next validation experiment or diagnostic. Compare deltas and sample "
            "coverage. Never assume missing observations are zero. Pick only a permitted label.",
            prompt,
            choices,
        )
    except (OSError, RuntimeError, KeyError, ValueError) as exc:
        return {"choice": None, "issue": type(exc).__name__}
    return answer


def _options(trials, probes):
    if len(trials) == 1 and not probes:
        return list(PROBES)
    candidates = (
        [x for x in STRATEGIES if x not in trials] if len(trials) < TRIALS else []
    )
    if len(trials) >= 2:
        candidates += [x for x in PROBES if x not in probes]
        candidates += ["freeze", "stop"]
    return candidates


def _search(frames, protocol, model, folder):
    family = protocol["signal"]
    if any(len(f) != VALIDATION[1] + 2 for f in frames.values()):
        raise ValueError("Validation process requires a strict prefix")
    events = []
    trials = {}
    probes = {}
    previous = digest(protocol)
    for index in range(CALLS):
        if not index:
            options = ["momentum", "reversion"]
            prompt = {
                "question": protocol["question"],
                "request": "Identify the requested strategy family.",
            }
        else:
            options = _options(trials, probes)
            prompt = {
                "family": family,
                "goal": "Higher high-volatility net Sharpe vs same unscaled signal.",
                "actions": options,
                "budget_left": CALLS - index,
                "meaning": "full or mild volatility reduction, suffix = lookback days. "
                "Diagnose the best completed trial. freeze locks highest eligible validation delta. "
                "stop abandons without testing.",
                "validation": {k: _brief(v) for k, v in trials.items()},
                "diagnostics": dict(probes),
                "last_issue": events[-1].get("issue"),
            }
        answer = _choose(model, prompt, options)
        choice = answer.get("choice")
        event = {
            "previous": previous,
            "prompt": prompt,
            "options": options,
            "answer": answer,
        }
        if choice not in options:
            event["issue"] = "invalid_proposal_charged_no_execution"
        elif not index:
            if choice != family:
                event["issue"] = "model_interpretation_rejected_using_declared_family"
            event["declared"] = family
        elif choice in STRATEGIES:
            results = _block(frames, family, choice, VALIDATION)
            trials[choice] = results
            event["observed"] = results
        elif choice in PROBES:
            name = _best(trials) or next(iter(trials))
            probes[choice] = {
                "trial": name,
                "results": _diagnose(choice, family, name, trials, frames),
            }
            event["observed"] = probes[choice]
        previous = digest(event)
        if folder is not None:
            _store(folder / f"event-{index + 1:02d}.json", event)
        events.append(event)
        if choice in options and choice in ("freeze", "stop"):
            best = _best(trials) if choice == "freeze" else None
            return events, trials, best, ("sealed" if best else "abstained")
    return events, trials, None, "budget_exhausted"


def _protocol(question, model):
    if len(question) > 200 or any(c in question for c in "[]<>\r\n"):
        raise ValueError("Hypothesis too long")
    settings = plan(question)
    return {
        **settings,
        "sample_start": "2018-11-01",
        "endpoint": "2022-05-31",
        "selection": "Largest mean validation high-volatility Sharpe difference. "
        "Require a defined difference for every symbol and >=12 affected symbol-days. "
        "Break ties by first proposal. Diagnostics are advisory.",
        "risk_rule": "On days above train Q75 of trailing 20-day return volatility, "
        "scale exposure by train median / observed volatility in full mode. "
        "Mild mode takes half the reduction.",
        "secondary_controls": [],
        "model": model.name,
        "model_digest": model.digest,
        "runtime": model.version,
        "max_calls": CALLS,
        "trial_budget": TRIALS,
        "max_generated_tokens_per_call": TOKEN_BUDGET,
        "researcher_sha256": hashlib.sha256(Path(__file__).read_bytes()).hexdigest(),
        "agent_sha256": code_hash(),
    }


def _report(summary):
    verdict = summary.get("verdict", "not_evaluated")
    sentences = {
        "insufficient": "部分窗口样本不足或夏普差值缺失，无法支持该假设。",
        "stop": "至少一项固定标准未通过，停止推进。",
        "supported": "该假设通过本段历史样本的描述性标准，尚无统计显著性结论。",
        "not_evaluated": "未进入留出集。",
    }
    lines = [
        "# 波动率预算验证记录",
        "",
        sentences[verdict],
        "",
        "研究问题　" + summary["protocol"]["question"].replace("\n", " "),
        "",
        f"状态 {summary['status']}　已用 {summary['calls']} 次模型调用，{len(summary['trials'])} 个参数试验。",
        "",
        "| 验证集候选 | 高波动夏普差 | 受影响股票日 |",
        "|---|---:|---:|",
    ]
    for label, row in summary["trials"].items():
        lines.append(f"| {label} | {row['delta']} | {row['affected']} |")
    if summary["holdout_reads"]:
        lines.extend(
            [
                "",
                f"锁定 {summary['choice']}，历史留出集只打开一次。",
                "",
                "| 测试窗口 | 高波动夏普差 | 受影响股票日 | 最差回撤未恶化 |",
                "|---|---:|---:|---|",
            ]
        )
        for row in summary["blocks"]:
            lines.append(
                f"| {row['first_signal']} 至 {row['last_mark']} | {_brief(row)['delta']} "
                f"| {row['affected']} | {'是' if row['dd_ok'] else '否'} |"
            )
    lines += [
        "",
        "缺失值标为 None。范围仅限 AAPL、TSLA、NVDA 的选定历史区段，未做前向实测。",
    ]
    return "\n".join(lines) + "\n"


def run(question, model, output=OUTPUT):
    start = perf_counter()
    protocol = _protocol(question, model)
    family = protocol["signal"]
    folder = Path(output) / family
    folder.mkdir(parents=True, exist_ok=True)
    if (folder / "summary.json").exists():
        raise FileExistsError(
            "Existing study. Read summary.json instead of reusing the holdout."
        )
    frames = _load(VALIDATION[1] + 2)
    protocol["validation_hashes"] = {k: source_hash(f) for k, f in frames.items()}
    _store(folder / "protocol.json", protocol)
    events, trials, best, status = _search(frames, protocol, model, folder)
    summary = {
        "protocol": protocol,
        "calls": len(events),
        "status": status,
        "choice": best,
        "issues": [e["issue"] for e in events if "issue" in e],
        "trials": {k: _brief(v) for k, v in trials.items()},
        "trace_sha256": digest(events[-1]),
        "tokens": sum(
            e["answer"].get(k, 0)
            for e in events
            for k in ("input_tokens", "output_tokens")
        ),
        "actions": [e["answer"].get("choice") for e in events],
        "holdout_reads": 0,
    }
    if best:
        # An independent validation replay must match before opening the holdout.
        if digest(_block(frames, family, best, VALIDATION)) != digest(trials[best]):
            raise ValueError("Validation did not reproduce")
        _store(folder / "test-claim.json", summary)
        full = _load(900)
        if any(
            source_hash(full[k].iloc[: len(v)]) != protocol["validation_hashes"][k]
            for k, v in frames.items()
        ):
            raise ValueError("Validation source changed during run")
        blocks = [_block(full, family, best, (t, t + 78)) for t in range(*TEST, 80)]
        summary.update(
            holdout_reads=1,
            blocks=blocks,
            sources={k: source_hash(v) for k, v in full.items()},
            **review(blocks),
        )
    summary["seconds"] = round(perf_counter() - start, 4)
    _store(folder / "receipt.json", {"summary_sha256": digest(summary)})
    _store(folder / "summary.json", summary)
    with (folder / "report.md").open("x", encoding="utf8") as stream:
        stream.write(_report(summary))
    return summary


def verify(folder):
    """Check event chain and replay the model choices against the validation prefix only."""

    def read(name):
        return json.loads((folder / name).read_text(encoding="utf8"))

    summary = read("summary.json")
    protocol = read("protocol.json")
    if (
        read("receipt.json")["summary_sha256"] != digest(summary)
        or summary["protocol"] != protocol
        or protocol["researcher_sha256"]
        != hashlib.sha256(Path(__file__).read_bytes()).hexdigest()
        or protocol["agent_sha256"] != code_hash()
    ):
        raise ValueError("Protocol, report or code mismatch")
    frames = _load(VALIDATION[1] + 2)
    if {k: source_hash(v) for k, v in frames.items()} != protocol["validation_hashes"]:
        raise ValueError("Validation data changed")
    logs = [read(f"event-{i + 1:02d}.json") for i in range(summary["calls"])]
    answers = iter([e["answer"] for e in logs])

    class Tape:
        def ask(self, role, prompt, options):
            return next(answers)

    events, trials, best, status = _search(frames, protocol, Tape(), None)
    if (
        events != logs
        or digest(events[-1]) != summary["trace_sha256"]
        or status != summary["status"]
        or best != summary["choice"]
        or {k: _brief(v) for k, v in trials.items()} != summary["trials"]
        or summary["holdout_reads"] != int(bool(best))
    ):
        raise ValueError("Validation trace mismatch")
    if best:
        claim = read("test-claim.json")
        if (
            claim.get("holdout_reads") != 0
            or claim["choice"] != best
            or claim["trace_sha256"] != summary["trace_sha256"]
            or any(
                summary[key] != value
                for key, value in review(summary["blocks"]).items()
            )
        ):
            raise ValueError("Holdout decision mismatch")
    if (folder / "report.md").read_text(encoding="utf8") != _report(summary):
        raise ValueError("Report differs from checked decision")
    return {
        "validated_calls": len(events),
        "trials": len(trials),
        "holdout_reopened": False,
    }


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--hypothesis", default=QUESTION)
    parser.add_argument("--model", default=DEFAULT_MODEL)
    parser.add_argument(
        "--verify",
        action="store_true",
        help="Check saved decisions without reopening the test set",
    )
    args = parser.parse_args(argv)
    if args.verify:
        print(verify(OUTPUT / plan(args.hypothesis)["signal"]))
        return 0
    result = run(args.hypothesis, Ollama(args.model))
    print(
        json.dumps({k: v for k, v in result.items() if k not in ("protocol", "blocks")})
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
