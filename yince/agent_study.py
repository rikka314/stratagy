"""Constrained research DSL. Candidate selection never receives the test segment."""

from __future__ import annotations

import hashlib
import json
import math
import re
from pathlib import Path

import numpy as np
import pandas as pd

ROOT = Path(__file__).resolve().parents[1]
OUT = ROOT / "model-test" / "outputs" / "yince" / "agent"
SERIES = {"AAPL": "aapl_clean", "TSLA": "tsla", "NVDA": "nvda"}
QUESTION = "Does high-volatility risk sizing improve momentum?"
WINDOWS = (5, 20, 60)
FEE = 0.0003
TRAIN_END = 320
VALIDATION = (340, 532)
TEST = (552, 872)


def digest(value) -> str:
    encoded = json.dumps(
        value, ensure_ascii=False, sort_keys=True, allow_nan=False
    ).encode()
    return hashlib.sha256(encoded).hexdigest()


def code_hash():
    return digest(
        {
            p.name: hashlib.sha256(p.read_bytes().replace(b"\r\n", b"\n")).hexdigest()
            for p in sorted(Path(__file__).parent.glob("agent*.py"))
        }
    )


def plan(hypothesis: str) -> dict:
    """Fail closed on unsupported or ambiguous requests. Expose the precise interpretation."""
    question = hypothesis.strip().lower()
    momentum = re.search("动量|趋势|momentum|trend", question)
    reversal = re.search("反转|均值回归|reversion|reversal", question)
    if (
        bool(momentum) == bool(reversal)
        or not re.search("波动|风险预算|volatil|risk budget", question)
        or re.search(
            r"\d|a股|a 股|做空|leverage|short selling|low vol|低波动", question
        )
    ):
        raise ValueError(
            "Supported study: high-volatility risk sizing for momentum OR mean reversion"
        )
    return {
        "question": hypothesis,
        "signal": "momentum" if momentum else "reversion",
        "windows": list(WINDOWS),
        "trial_budget": len(WINDOWS),
        "risk_rule": "When trailing 20-close volatility exceeds its train 75th percentile, "
        "multiply active exposure by train median volatility / current volatility.",
        "selection": "Maximize mean net annualized Sharpe of unscaled validation signal. "
        "Tie break by shorter lookback. No test selection.",
        "control": "same unscaled signal",
        "secondary_controls": ["half", "buy_hold"],
        "gate": "Require high-volatility Sharpe gain in at least 3/4 paired blocks, "
        "positive mean gain, at least 12 affected stock-days per block and no worse "
        "whole-block worst drawdown in every block. No claim of statistical significance.",
        "training_end_exclusive": TRAIN_END,
        "validation": list(VALIDATION),
        "test": list(TEST),
        "observation_count": 900,
        "endpoint": "2025-12-31",
        "embargo_bars": 20,
        "execution": "t close -> next open target -> following open mark, flat at block boundaries, "
        "3 bps per absolute target change including initial and final fills, no drift adjustment.",
    }


def prices(symbol: str) -> pd.DataFrame:
    path = ROOT / "data" / f"{SERIES[symbol]}_daily.csv"
    data = pd.read_csv(path, usecols=["date", "open", "close"], parse_dates=["date"])
    frame = data[data.date <= "2025-12-31"].tail(900).reset_index(drop=True)
    values = frame[["open", "close"]].to_numpy()
    if (
        len(frame) != 900
        or frame.date.duplicated().any()
        or not frame.date.is_monotonic_increasing
        or not np.isfinite(values).all()
        or (values <= 0).any()
    ):
        raise ValueError(f"Invalid study sample for {symbol}")
    return frame


def source_hash(frame):
    return hashlib.sha256(
        frame.to_csv(index=False, lineterminator="\n").encode()
    ).hexdigest()


def signal(frame: pd.DataFrame, family: str, lookback: int):
    if lookback not in WINDOWS or family not in ("momentum", "reversion"):
        raise ValueError("Unregistered candidate")
    change = frame.close.pct_change(lookback, fill_method=None)
    active = change.gt(0) if family == "momentum" else change.lt(0)
    vol = frame.close.pct_change(fill_method=None).rolling(20).std()
    train = vol.iloc[:TRAIN_END]
    high = vol.gt(train.quantile(0.75))
    risk = (train.median() / vol.where(vol > 0)).where(high, 1.0).clip(0, 1).fillna(0.0)
    return active.to_numpy(dtype=float), high.to_numpy(), risk.to_numpy()


def execute(frame, target, start: int, end: int, fee: float = FEE):
    """Return one series per decision. The last zero trade closes the account."""
    if not 0 <= start < end <= len(frame) - 2:
        raise ValueError("Incomplete execution horizon")
    w = np.asarray(target[start:end], dtype=float)
    if (
        len(w) != end - start
        or not np.isfinite(w).all()
        or (w < 0).any()
        or (w > 1).any()
    ):
        raise ValueError("Invalid positions")
    opens = frame.open.iloc[start + 1 : end + 2].to_numpy(dtype=float)
    turnover = np.abs(np.diff(w, prepend=0.0))
    turnover[-1] += w[-1]
    gross = w * (opens[1:] / opens[:-1] - 1)
    return gross - fee * turnover, turnover


def sharpe(r):
    return (
        float(np.mean(r) / np.std(r, ddof=1) * math.sqrt(252))
        if (len(r) >= 2 and np.std(r, ddof=1) > 1e-12)
        else None
    )


def drawdown(r):
    equity = np.cumprod(np.r_[1.0, 1 + r])
    return float(np.min(equity / np.maximum.accumulate(equity) - 1))


def validation_scores(frame, family):
    # The caller supplies a prefix, so even an accidental future read cannot access the holdout.
    if len(frame) != VALIDATION[1] + 2:
        raise ValueError("Supply only the validation prefix")
    scores = {}
    for k in WINDOWS:
        base, _, _ = signal(frame, family, k)
        net, _ = execute(frame, base, *VALIDATION)
        scores[k] = sharpe(net)
    return scores


def block(frame, family, lookback, start, end):
    active, high, risk = signal(frame.iloc[:end], family, lookback)
    mask = high[start:end]
    models = {
        "base": active,
        "sized": active * risk,
        "half": np.full(end, 0.5),
        "buy_hold": np.ones(end),
    }
    result = {}
    for name, target in models.items():
        net, turn = execute(frame, target, start, end)
        result[name] = {
            "net_return": float((net + 1).prod() - 1),
            "sharpe": sharpe(net),
            "high_vol_sharpe": sharpe(net[mask]),
            "max_drawdown": drawdown(net),
            "turnover": float(turn.sum()),
            "cost": float(turn.sum() * FEE),
            "position_mean": float(target[start:end].mean()),
            "path_sha256": digest(net.round(12).tolist()),
        }
    a, b = [result[m]["high_vol_sharpe"] for m in ("sized", "base")]
    return {
        "start": str(frame.date.iloc[start].date()),
        "last_mark": str(frame.date.iloc[end + 1].date()),
        "affected": int((mask & (active[start:end] > 0)).sum()),
        "models": result,
        "delta": a - b if a is not None and b is not None else None,
    }


def review(blocks):
    complete = len(blocks) == 4 and all(
        b["delta"] is not None and b["affected"] >= 12 for b in blocks
    )
    checks = {
        "coverage": complete,
        "breadth": sum((b["delta"] or 0.0) > 0 for b in blocks) >= 3,
        "mean_gain": complete and sum(b["delta"] for b in blocks) > 0,
        "drawdown": all(b["dd_ok"] for b in blocks),
    }
    return {
        "checks": checks,
        "verdict": "insufficient"
        if not complete
        else ("supported" if all(checks.values()) else "stop"),
    }


def study(hypothesis=QUESTION, symbols=tuple(SERIES), model=None):
    if (
        not symbols
        or len(set(symbols)) != len(symbols)
        or not set(symbols) <= set(SERIES)
    ):
        raise ValueError("Choose unique symbols from AAPL, NVDA, TSLA")
    spec = plan(hypothesis)
    roles = {}
    if model:
        packet = {
            "hypothesis": hypothesis,
            "momentum": "buy on positive trailing return (动量)",
            "reversion": "buy on negative trailing return (均值回归)",
        }
        proposal = model.ask(
            "Research planner. Select the signal family named in the hypothesis.",
            packet,
            ("momentum", "reversion"),
        )
        if proposal["choice"] != spec["signal"]:
            raise ValueError(
                "Planner did not confirm the declared hypothesis. No execution performed."
            )
        roles["planner"] = {"input": packet, "response": proposal}
    frames = {s: prices(s) for s in symbols}
    dates = frames[symbols[0]].date
    if not all(f.date.equals(dates) for f in frames.values()):
        raise ValueError("Unpaired calendars")
    validation = {
        s: validation_scores(f.iloc[: VALIDATION[1] + 2], spec["signal"])
        for s, f in frames.items()
    }
    scores = {
        k: float(np.mean([v[k] for v in validation.values()]))
        for k in WINDOWS
        if all(v[k] is not None for v in validation.values())
    }
    if not scores:
        raise ValueError("No eligible validation candidates")
    choice = max(scores, key=scores.get)
    lock = {
        "spec": spec,
        "lookback": choice,
        "code_sha256": code_hash(),
        "model_digest": model.digest if model else None,
        # JSON object keys are strings. Canonicalize before hashing so reload preserves the digest.
        "validation_by_symbol": {
            s: {str(k): v for k, v in trial.items()} for s, trial in validation.items()
        },
        "sources": {s: source_hash(f) for s, f in frames.items()},
    }
    frozen_hash = digest(lock)
    results = []
    for t in range(TEST[0], TEST[1], 80):
        # Two trailing bars per block are reserved for fills and marks.
        rows = {
            s: block(f, spec["signal"], choice, t, t + 78) for s, f in frames.items()
        }
        deltas = [x["delta"] for x in rows.values()]
        delta = float(np.mean(deltas)) if None not in deltas else None
        worst = {
            m: min(r["models"][m]["max_drawdown"] for r in rows.values())
            for m in ("base", "sized")
        }
        results.append(
            {
                "symbols": rows,
                "delta": delta,
                "dd_ok": worst["sized"] >= worst["base"],
                "affected": sum(r["affected"] for r in rows.values()),
            }
        )
    decision = review(results)
    if model:
        # Reviewer never returns code, tool names, parameters or an actionable signal.
        packet = {
            "protocol": spec["gate"],
            "blocks": [
                {k: v for k, v in row.items() if k != "symbols"} for row in results
            ],
            "constraint": "If any delta is null or affected <12 in any block, select insufficient.",
        }
        reply = model.ask(
            "Independent research reviewer. Determine whether the evidence clears this gate.",
            packet,
            ("supported", "stop", "insufficient"),
        )
        roles["reviewer"] = {
            "input": packet,
            "response": reply,
            "agrees_with_gate": reply["choice"] == decision["verdict"],
        }
    return {
        "engine": "ollama" if model else "local-policy",
        "model": model.name if model else None,
        "roles": roles,
        "lock": lock,
        "lock_sha256": frozen_hash,
        "blocks": results,
        "test_windows": len(results),
        **decision,
        "conclusion": {
            "supported": "The sizing rule met this sample's descriptive gate.",
            "stop": "The sizing rule failed at least one required check.",
            "insufficient": "Sparse affected days or undefined Sharpe prevent adjudication.",
        }[decision["verdict"]],
        "limitations": "Selected US securities only. Historical, adjusted data. No live fills or significance test.",
    }
