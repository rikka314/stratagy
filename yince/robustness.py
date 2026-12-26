"""Independent, post-hoc sensitivity checks on an existing YINCE full run.

Reads only frozen OHLCV, the content-hashed summary and archived daily rows.
No signal generator, model, training routine or benchmark simulator is called.
"""
from __future__ import annotations

import argparse
from hashlib import sha256
import json
import os
from pathlib import Path
import re
import tempfile

import numpy as np
import pandas as pd

BASE = Path(__file__).resolve().parents[1] / "model-test" / "outputs"
DEFAULT = BASE / "yince" / "full" / "summary.json"
CONTROLS = ("Buy & Hold", "Half", "Matched")
MAIN_BLOCK = 20


def holm(p_values):
    """Family-wise adjustment including monotone step-down and ties."""
    values = np.array(p_values, dtype=float)
    if values.ndim != 1 or not np.isfinite(values).all() or np.any((values < 0) | (values > 1)):
        raise ValueError("invalid p")
    idx = np.argsort(values)
    adjusted = np.empty_like(values)
    adjusted[idx] = np.minimum(1., np.maximum.accumulate(values[idx] * np.arange(len(idx), 0, -1)))
    return adjusted


def paired_weights(n, block, repetitions, rng):
    """Equal-length circular blocks within each fold, with final block truncated."""
    if not 0 < block <= n or repetitions < 1:
        raise ValueError("invalid sampling shape")
    starts = rng.integers(n, size=(repetitions, (n + block - 1) // block, 1))
    indexes = ((starts + np.arange(block)) % n).reshape(repetitions, -1)[:, :n]
    counts = np.zeros((repetitions, n), dtype=float)
    np.add.at(counts, (np.arange(repetitions)[:, None], indexes), 1)
    return counts / n


def block_estimates(net, positions, control, weights):
    """Date means and refitted static exposure benchmark in each paired draw.

    net and positions have dimensions [dates, symbols, candidates]. control is
    the aligned net series for a one-unit buy-and-hold sleeve per symbol.
    """
    days, symbols, models = positions.shape
    if net.shape != positions.shape or control.shape != (days, symbols) or weights.shape[1] != days:
        raise ValueError("sample mismatch")
    active = weights @ net.mean(axis=1)
    fixed = weights @ control
    hold = fixed.mean(axis=1, keepdims=True)
    exposure = (weights @ positions.reshape(days, -1)).reshape(-1, symbols, models)
    same = np.einsum("bs,bsm->bm", fixed, exposure) / symbols
    return np.stack([active - hold, active - hold * .5, active - same], axis=1)


def paired_bootstrap(folds, names, block=MAIN_BLOCK, repetitions=5000, seed=20261227):
    rng = np.random.default_rng(seed)
    durations = [len(x[0]) for x in folds]
    estimate = np.zeros((repetitions + 1, len(CONTROLS), len(names)))
    for (net, position, buy_hold), n in zip(folds, durations):
        w = np.vstack((np.full(n, 1 / n), paired_weights(n, block, repetitions, rng)))
        estimate += block_estimates(net, position, buy_hold, w) * n
    estimate *= 252 / sum(durations)
    effect = estimate[0]
    # Symmetric intervals invert the same two-sided bootstrap pivot used for p.
    # This matters for nonlinear contrasts with re-estimated exposures.
    distance = np.abs(estimate[1:] - effect)
    half_width = np.quantile(distance, .95, axis=0)
    lo, hi = effect - half_width, effect + half_width
    hits = distance >= np.abs(effect) - 1e-13
    p = (1 + hits.sum(axis=0)) / (repetitions + 1)
    return [dict(model=name, control=control, delta=float(effect[i, j]),
                 lower=float(lo[i, j]), upper=float(hi[i, j]), p=float(p[i, j]))
            for i, control in enumerate(CONTROLS) for j, name in enumerate(names)]


def _match(actual, expected, field, tol=1e-10):
    if np.shape(actual) != np.shape(expected) or not np.allclose(actual, expected, atol=tol, rtol=0):
        raise ValueError(f"independent reconstruction diverged: {field}")
    return float(np.max(np.abs(np.asarray(actual) - np.asarray(expected))))


def reconstruct(position, opening, rate):
    """Vector of daily weights indexed by opening dates, excluding liquidation."""
    position = np.asarray(position, dtype=float)
    if position.ndim != 2 or len(opening) != len(position) + 1:
        raise ValueError("inconsistent holding periods")
    if not np.isfinite(position).all() or ((position < 0) | (position > 1)).any():
        raise ValueError("invalid weight")
    moved = np.zeros(len(position))
    prior = None
    for i, op in enumerate(opening):
        if not np.isfinite(op):
            if i == len(position):
                raise ValueError("missing liquidation open")
            keep = position[i - 1] if i else np.zeros(position.shape[1])
            _match(position[i], keep, "trade on missing open")
            continue
        if op <= 0:
            raise ValueError("non-positive open")
        if i and prior is not None:
            moved[i-1] = op / prior - 1
        prior = op
    traded = np.zeros_like(position)
    traded[0] = position[0]
    traded[:-1] += np.abs(position[1:] - position[:-1])
    traded[-1] += position[-1]
    return moved, traded, moved[:, None] * position - rate * traded


def _raw(source, market):
    root = source / f"full_{market['market'].lower()}_deans_60"
    frames = {}
    for symbol, expected in market["source_hashes"].items():
        if not re.fullmatch(r"[A-Z]{1,6}|[0-9]{6}", symbol):
            raise ValueError("unexpected ticker")
        path = root / "data_snapshot" / (symbol + "_daily.csv")
        if sha256(path.read_bytes()).hexdigest() != expected:
            raise ValueError(f"source hash changed: {symbol}")
        frame = pd.read_csv(path, parse_dates=["date"], dtype={"symbol": str}).set_index("date")
        if (not frame.symbol.eq(symbol).all() or not frame.market.eq(market["market"]).all()
                or frame.index.has_duplicates or not frame.index.is_monotonic_increasing):
            raise ValueError("price identity mismatch")
        frames[symbol] = frame
    return frames


def verify_panel(panel, market, names, raw, threshold):
    dates = pd.to_datetime(market["dates"])
    calendar = sorted(set().union(*(df.index for df in raw.values())))
    end = min(df.index.max() for df in raw.values())
    expected = pd.DatetimeIndex([d for d in calendar if d <= end][-505:])
    if (not dates.equals(expected[1:]) or len(market["folds"]) != 4
            or len(market["folds"]) != panel.fold.nunique()):
        raise ValueError("test dates differ from frozen calendar")
    if (panel.isna().any().any() or panel.duplicated(["date", "symbol"]).any()
            or len(panel) != market["symbol_days"] or panel.symbol.nunique() != market["included"]
            or not dates.equals(pd.DatetimeIndex(sorted(panel.date.unique())))):
        raise ValueError("invalid or unpaired panel")
    flagged, maxerr, groups = [], 0., []
    for i, fold in enumerate(market["folds"]):
        block = panel.loc[panel.fold == fold["fold"]].sort_values(["date", "symbol"])
        days = dates[(dates > fold["start"]) & (dates <= fold["end"])]
        index = days.insert(0, pd.Timestamp(fold["start"]))
        if fold["fold"] != i + 1 or not index.equals(expected[i*126 : (i+1)*126+1]):
            raise ValueError("noncontiguous test fold")
        excluded = {r["symbol"] for r in market["excluded"] if r["fold"] == fold["fold"]}
        if set(block.symbol) != set(raw) - excluded or block.symbol.nunique() != fold["symbols"]:
            raise ValueError("universe mismatch")
        for symbol, rows in block.groupby("symbol", sort=True):
            if not pd.DatetimeIndex(rows.date).equals(days):
                raise ValueError("gaps in calendar")
            observed = raw[symbol]
            prices = observed.open.reindex(index).to_numpy()
            shocks = observed[["open", "close"]].pct_change(fill_method=None).abs().max(axis=1)
            for day in index.intersection(shocks[shocks > threshold].index):
                move = observed[["open", "close"]].pct_change(fill_method=None).loc[day]
                flag = {"symbol": symbol, "date": str(day.date()), **move.to_dict()}
                if flag not in flagged:
                    flagged.append(flag)
            holdings = rows[["position|" + m for m in names]].to_numpy()
            move, turn, net = reconstruct(holdings, prices, market["cost_rate"])
            maxerr = max(maxerr, _match(rows.move.to_numpy(), move, "open return"),
                         _match(rows[["turnover|" + m for m in names]], turn, "turnover"),
                         _match(rows[["net|" + m for m in names]], net, "net"))
        groups.append(block)
    if sum(map(len, groups)) != len(panel):
        raise ValueError("unexpected fold")
    rebuilt = pd.concat(groups).groupby("date")[["net|" + m for m in names]].mean()
    for row in market["metrics"]:
        model = row["model"]
        daily = rebuilt["net|" + model]
        nav = (1. + daily).cumprod()
        maxerr = max(maxerr, _match(nav.iat[-1]-1, row["total"], "terminal return"))
        _match(nav, market["curves"][model], "NAV", tol=5.1e-8)
    for model, weight in zip(CONTROLS[:2], (1., .5)):
        _match(panel["position|" + model], np.full(len(panel), weight), "control")
    return groups, flagged, maxerr


def samples(blocks, candidates):
    result = []
    for b in blocks:
        days, symbols = b.date.nunique(), b.symbol.nunique()
        def cube(field):
            return b[[field + "|" + m for m in candidates]].to_numpy().reshape(days, symbols, -1)
        result.append((cube("net"), cube("position"), b["net|Buy & Hold"].to_numpy().reshape(days, symbols)))
    return result


def sensitivity(groups, names):
    """Scale only the higher-volatility leg down to the lower realised volatility."""
    daily = pd.concat(groups).groupby("date")[["net|" + n for n in names]].mean()
    benchmark = daily["net|Buy & Hold"]
    out = {}
    for n in names:
        net = daily["net|" + n]
        s1, s2 = net.std(), benchmark.std()
        common = min(s1, s2)
        delta = (net * (common / s1) - benchmark * (common / s2)) if common else None
        out[n] = {"total": float((1+net).prod()-1),
                  "vol_match": float(252 * delta.mean()) if common else None}
    return out


def analyze(summary=DEFAULT, source=BASE, repetitions=5000, lengths=(20, 10, 40)):
    path = Path(summary)
    data = json.loads(path.read_bytes())
    if not re.fullmatch(r"\d{8}T\d{12}Z", data["run"]):
        raise ValueError("invalid archived run")
    folder = path.parent if path.parent.name == data["run"] else path.parent / data["run"]
    base = {k: v for k, v in data.items() if k not in ("run", "fingerprint", "artifacts")}
    if (sha256(json.dumps(base, sort_keys=True, allow_nan=False).encode()).hexdigest() != data["fingerprint"]
            or json.loads((folder / "summary.json").read_bytes()) != data
            or sorted(m["market"] for m in data["markets"]) != ["CN_A", "US"]
            or data["protocol"]["preset"] != "full" or data["source"] != "frozen"):
        raise ValueError("wrong or modified full summary")
    result = {"run": data["run"], "fingerprint": data["fingerprint"], "repetitions": repetitions,
              "main_block": MAIN_BLOCK, "method": "paired circular blocks within each fold",
              "adjustment": "Holm", "code_hash": sha256(Path(__file__).read_bytes()).hexdigest(),
              "markets": {}, "comparisons": {n: [] for n in lengths}}
    for market in data["markets"]:
        m = market["market"]
        file = m + "-daily.csv.gz"
        if sha256((folder / file).read_bytes()).hexdigest() != data["artifacts"][file]:
            raise ValueError("daily hash mismatch")
        panel = pd.read_csv(folder / file, dtype={"symbol": str}, parse_dates=["date"])
        names = [r["model"] for r in market["metrics"]]
        if (len(names) != len(set(names)) or len(names) != 12
                or len(market["source_hashes"]) != 60 or len(market["dates"]) != 504
                or market["cost_rate"] != data["protocol"]["rates"][m]):
            raise ValueError("incomplete full benchmark")
        candidates = [n for n in names if n not in CONTROLS]
        groups, flagged, error = verify_panel(panel, market, names, _raw(Path(source), market),
                                               data["protocol"]["max_abs_jump"])
        samples_by_fold = samples(groups, candidates)
        stresses = {"original": sensitivity(groups, names)}
        if flagged:
            bad = {r["symbol"] for r in flagged}
            stresses["without_flagged"] = sensitivity([b.loc[~b.symbol.isin(bad)] for b in groups], names)
            flat = [b.copy() for b in groups]
            for shock in flagged:
                for b in flat:
                    ix = (b.symbol == shock["symbol"]) & (b.date == shock["date"])
                    for model in names:
                        b.loc[ix, "net|" + model] -= b.loc[ix, "position|" + model] * b.loc[ix, "move"]
            stresses["flat_flagged_open_move"] = sensitivity(flat, names)
        result["markets"][m] = {"flags": flagged, "max_error": error, "stress": stresses,
                                "rows": len(panel), "series": len(panel)*len(names)}
        for n in lengths:
            estimates = paired_bootstrap(samples_by_fold, candidates, n, repetitions,
                                         seed=20261227 + (0 if m == "US" else 1))
            result["comparisons"][n].extend({"market": m, **x} for x in estimates)
    for contrasts in result["comparisons"].values():
        for row, corrected in zip(contrasts, holm([r["p"] for r in contrasts])):
            row["holm"] = float(corrected)
    return result


def publish(result, output):
    body = json.dumps(result, allow_nan=False, indent=2)
    output.parent.mkdir(exist_ok=True, parents=True)
    with tempfile.NamedTemporaryFile(dir=output.parent, delete=False, mode="w", encoding="utf8") as f:
        f.write(body)
    os.replace(f.name, output)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--summary", type=Path, default=DEFAULT)
    parser.add_argument("--source", type=Path, default=BASE)
    parser.add_argument("--publish", action="store_true", help="Publish the verified local full cohort")
    opts = parser.parse_args()
    result = analyze(opts.summary, opts.source)
    if opts.publish:
        if opts.summary.resolve() != DEFAULT.resolve():
            parser.error("publish reads only the current default summary")
        if result["fingerprint"] != json.loads(DEFAULT.read_bytes())["fingerprint"]:
            raise RuntimeError("run changed during analysis")
        publish(result, DEFAULT.parent.parent / "robustness" / "summary.json")
        print(result["run"], "published", len(result["comparisons"][MAIN_BLOCK]), "paired tests")
    else:
        print(json.dumps(result, allow_nan=False, indent=2))
