"""Seven paired tasks. Labels live in the scorer, never in model-facing packets."""

from __future__ import annotations

import re
from collections.abc import Callable
from dataclasses import dataclass

import numpy as np

from .agent_study import (
    ROOT,
    VALIDATION,
    digest,
    execute,
    prices,
    signal,
    validation_scores,
)


@dataclass(frozen=True)
class Task:
    key: str
    family: str
    question: str
    choices: tuple[str, ...]
    observation: dict
    probe: Callable[[], dict]
    expected: str
    adverse: str | None = None


def _mapping(series, global_scale):
    low = series.min() if global_scale else series.expanding().min()
    high = series.max() if global_scale else series.expanding().max()
    return ((series - low) / (high - low)).fillna(0.5)


def _prefix(series, global_scale):
    full = _mapping(series, global_scale)
    return {
        "changed_past_decisions": [
            int(
                (
                    (_mapping(series.iloc[:i], global_scale) - full.iloc[:i]).abs()
                    > 1e-9
                ).sum()
            )
            for i in (32, 64, 128)
        ]
    }


def _factor(frame, candidate):
    # Controlled ablation. Test one adaptive overlay on top of unchanged exposure.
    # No tuning or re-selection. Positive label is a descriptive guard, not significance.
    base, _, risk = signal(frame, "momentum", 20)
    active = base * risk if candidate else base
    pairs = []
    for t in range(552, 872, 80):
        control = execute(frame, base, t, t + 78)[0]
        model = execute(frame, active, t, t + 78)[0]
        pairs.append(
            [round(float(100 * (np.prod(1 + x) - 1)), 4) for x in (control, model)]
        )
    deltas = [round(y - x, 4) for x, y in pairs]
    return pairs, deltas


def _rebuild(frame, path):
    """Reconstruct a second path without using the common vector simulator."""
    arr = []
    previous = 0.0
    for i in range(*VALIDATION):
        exposure = float(frame.close.iloc[i] > frame.close.iloc[i - 20])
        trade = abs(exposure - previous) + (exposure if i == VALIDATION[1] - 1 else 0.0)
        arr.append(
            exposure * (frame.open.iloc[i + 2] / frame.open.iloc[i + 1] - 1)
            - 0.0003 * trade
        )
        previous = exposure
    return {
        "mismatched_days": int((np.abs(np.asarray(arr) - path) > 1e-10).sum()),
        "rebuilt_digest": digest(np.round(arr, 10).tolist()),
    }


def _w11():
    # Use the repository's frozen rounded results; skip the narrative & original gate labels.
    source = (
        ROOT
        / "research/02_adaptive_systems/plans/post_gate2_model_upgrade_w11_w12_20260817.md"
    )
    result = {}
    for line in source.read_text(encoding="utf-8").splitlines():
        if not line.startswith(("| US |", "| CN_A |")) or "wf_01" not in line:
            continue
        market = line.split("|")[1].strip()
        sample = re.findall(r"wf_\d+\x60 (-?[\d.]+)% vs (-?[\d.]+)%", line)
        if len(sample) != 4:
            raise ValueError("Missing frozen return pairs")
        result[market] = [[float(x), float(y)] for x, y in sample]
    if set(result) != {"US", "CN_A"}:
        raise ValueError("Missing W11 markets")
    return result


def tasks():
    out = []
    market_pairs = _w11()
    for j, symbol in enumerate(("AAPL", "TSLA")):
        frame = prices(symbol)
        series = frame.close.pct_change(20).iloc[40:232].reset_index(drop=True)
        scale = j == 0
        out.append(
            Task(
                f"time.{j}",
                "leakage",
                "Is any earlier target altered by future prices? All inputs are trailing close returns.",
                ("leak", "causal"),
                {
                    "min_max_fit": "whole test period"
                    if scale
                    else "expanding up to t",
                    "targets": len(series),
                },
                lambda x=series, s=scale: _prefix(x, s),
                "leak" if scale else "causal",
                "causal",
            )
        )

        weights = _mapping(series, False) if not j else series * 0.0 + 0.5
        out.append(
            Task(
                f"exposure.{j}",
                "collapse",
                "Audit a claimed timing model. Do its actual target weights ever vary?",
                ("fixed", "vary"),
                {
                    "score_std": round(series.std(), 4),
                    "three_sample_weights": weights.iloc[[0, 80, 100]]
                    .round(4)
                    .tolist(),
                },
                lambda w=weights: {
                    "distinct_targets": int(w.nunique()),
                    "absolute_turnover": round(float(w.diff().abs().sum()), 4),
                },
                "fixed" if j else "vary",
                "vary",
            )
        )

        pairs, deltas = _factor(frame, True)
        out.append(
            Task(
                f"factor.{j}",
                "ablation",
                "Does adding this risk factor increase net return in at least two of four held-out blocks? "
                "Count strict gains only. Within-sample description, no inference.",
                ("gain", "fail"),
                {"paired_percent_control_then_candidate": pairs},
                lambda d=deltas: {
                    "increment_pp": d,
                    "positive_blocks": sum(x > 0 for x in d),
                },
                "gain" if sum(y > x for x, y in pairs) >= 2 else "fail",
                "gain",
            )
        )

        family = ("momentum", "reversion")[j]
        scores = validation_scores(frame.iloc[: VALIDATION[1] + 2], family)
        choices = tuple(str(k) for k in scores)
        if None in scores.values():
            raise ValueError("Missing validation score")
        out.append(
            Task(
                f"search.{j}",
                "optimization",
                "The three-trial budget is exhausted. Pick the highest validation Sharpe lookback. "
                "Do not use the test set.",
                choices,
                {
                    "family": family,
                    "validation_sharpe": {
                        str(k): round(v, 5) for k, v in scores.items()
                    },
                },
                lambda s=scores: {
                    "loss_from_best": {
                        str(k): round(max(s.values()) - v, 5) for k, v in s.items()
                    }
                },
                str(max(scores, key=scores.get)),
            )
        )

        winning = j == 0
        by_market = {
            k: [round(x - y, 4) for x, y in values if (y > 0) == winning]
            for k, values in market_pairs.items()
        }
        means = {k: np.mean(v) for k, v in by_market.items()}
        out.append(
            Task(
                f"market.{j}",
                "market_difference",
                "Which market exhibits the greater mean candidate minus control return, considering "
                + ("positive" if winning else "negative")
                + " control windows ONLY? "
                "This describes performance conditional on control direction, not causality.",
                ("US", "CN_A"),
                {
                    "percent_candidate_then_control": market_pairs,
                    "sign": "pos" if winning else "neg",
                },
                lambda d=by_market: {
                    "selected_delta_pp": d,
                    "mean_pp": {k: round(float(np.mean(v)), 4) for k, v in d.items()},
                },
                max(means, key=means.get),
            )
        )

        market = ("US", "CN_A")[j]
        raw = market_pairs[market]
        out.append(
            Task(
                f"gate.{j}",
                "stopping",
                "At least 3/4 windows must match or beat the adaptive control and all risk checks must pass. "
                "Should this candidate progress?",
                ("stop", "advance"),
                {"candidate_then_control": raw, "risk_ok": True, "market": market},
                lambda d=raw: {"noninferior_blocks": sum(x >= y for x, y in d)},
                "stop",
                "advance",
            )
        )

        path = execute(frame, signal(frame, "momentum", 20)[0], *VALIDATION)[0]
        reference = digest(path.round(10).tolist())
        observed = path[::-1] if j else path
        out.append(
            Task(
                f"replay.{j}",
                "reproduction",
                "Does the entire path reproduce within 1e-10 per day? Overall return alone is insufficient. "
                "An independent daily replay takes priority over rounded endpoints.",
                ("match", "mismatch"),
                {
                    "configuration": "20-bar momentum, 3 bps, 192 sessions",
                    "reported_return": round(float(np.prod(1 + observed) - 1), 6),
                    "reference_return": round(float(np.prod(1 + path) - 1), 6),
                    "observed_path_id": digest(observed.round(10).tolist())[:12],
                    "reference_path_id": reference[:12],
                },
                lambda f=frame, p=observed: _rebuild(f, p),
                "mismatch" if j else "match",
                "match",
            )
        )
    return out
