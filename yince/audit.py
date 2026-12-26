"""Deterministic behavioral probes for time-series experiments.

A clean probe applies to the supplied examples and cut points only. Strategies
must reset their state for each call and return one value per input row.
"""

from __future__ import annotations

from time import perf_counter

import numpy as np
import pandas as pd


def _array(values, length=None):
    a = np.asarray(values, dtype=float)
    if a.ndim != 1 or not len(a) or (length is not None and len(a) != length):
        raise ValueError("Expected one value per row in a nonempty series")
    if not np.isfinite(a).all():
        raise ValueError("Nonfinite decision or return")
    return a


def _predict(predict, frame):
    output = predict(frame.copy(deep=True))
    if isinstance(output, pd.Series) and not output.index.equals(frame.index):
        raise ValueError("Output index differs from the input index")
    return _array(output, len(frame))


def prefix_check(predict, frame, cuts=None, atol=1e-9):
    """Count changed prefix comparisons. A row can be checked at multiple cuts."""
    if not np.isfinite(atol) or atol < 0:
        raise ValueError("Invalid tolerance")
    cuts = sorted(set(cuts if cuts is not None else [max(1, len(frame) * i // 4) for i in (1, 2, 3)]))
    if not cuts or cuts[0] < 1 or cuts[-1] >= len(frame):
        raise ValueError("Use at least one nonempty strict prefix")
    full = _predict(predict, frame)
    changed = checked = 0
    max_error = 0.0
    first = None
    for n in cuts:
        diff = np.abs(full[:n] - _predict(predict, frame.iloc[:n]))
        indices = np.flatnonzero(diff > atol)
        if indices.size:
            first = int(indices[0]) if first is None else min(first, int(indices[0]))
        changed += int(indices.size)
        checked += n
        max_error = max(max_error, float(diff.max()))
    return dict(changed=changed, checked=checked, max_error=max_error, first_changed=first)


def behavior_check(positions, scores=None, *, allow_constant=False):
    """Long-only targets. Mark passive controls explicitly to allow fixed exposure."""
    p = _array(positions)
    s = None if scores is None else _array(scores, len(p))
    problems = []
    if p.min() < -1e-9 or p.max() > 1 + 1e-9:
        problems.append("exposure_out_of_range")
    if not allow_constant and np.ptp(p) <= 1e-9:
        problems.append("fixed_despite_signal" if s is not None and np.ptp(s) > 1e-9
                        else "constant_exposure")
    return problems


def feature_check(predict, frame, columns, seed=42):
    """Mean absolute decision response to permutation. This is a diagnostic."""
    initial = _predict(predict, frame)
    effects = {}
    rng = np.random.default_rng(seed)
    for key in columns:
        perturbed = frame.copy()
        perturbed[key] = rng.permutation(frame[key].to_numpy())
        effects[key] = float(np.abs(initial - _predict(predict, perturbed)).mean())
    return effects


def quality_check(frame, *, max_abs_return=0.5):
    """Screen long-format price data, maintaining the submitted per-symbol order."""
    if frame.empty or "close" not in frame:
        return ["missing_prices"]
    if not np.isfinite(max_abs_return) or max_abs_return <= 0:
        raise ValueError("max_abs_return must be positive")
    issues = set()
    if "symbol" in frame and frame.symbol.isna().any():
        issues.add("missing_symbol")
    groups = frame.groupby("symbol", sort=False, dropna=False) if "symbol" in frame else [(None, frame)]
    for _, g in groups:
        if "date" not in g and not isinstance(g.index, pd.DatetimeIndex):
            issues.add("missing_calendar")
        dates = pd.to_datetime(g.date if "date" in g else g.index, errors="coerce")
        if dates.isna().any() or dates.duplicated().any() or not dates.is_monotonic_increasing:
            issues.add("invalid_calendar")
        prices = g[[k for k in ("open", "high", "low", "close") if k in g]].apply(
            pd.to_numeric, errors="coerce")
        if not np.isfinite(prices.to_numpy(dtype=float)).all() or (prices <= 0).any().any():
            issues.add("invalid_price")
        if "high" in prices and "low" in prices:
            if (prices.high < prices.max(axis=1)).any() or (prices.low > prices.min(axis=1)).any():
                issues.add("invalid_ohlc")
        if "volume" in g:
            v = pd.to_numeric(g.volume, errors="coerce")
            if not np.isfinite(v).all() or (v < 0).any():
                issues.add("invalid_volume")
        if "adjust" in g and g.adjust.nunique(dropna=False) != 1:
            issues.add("mixed_adjustment")
        moving = prices[[key for key in ("open", "close") if key in prices]]
        if moving.pct_change(fill_method=None).abs().gt(max_abs_return).any().any():
            issues.add("price_jump")
    return sorted(issues)


def paired_check(left, right, keys=("symbol", "date"), equal=()):
    """Require identical composite keys, and identical declared execution context."""
    columns = [*keys, *equal]
    if any(df.empty or not set(columns).issubset(df) for df in (left, right)):
        return ["missing_pair_data"]
    if any(df.duplicated(list(keys)).any() or df[columns].isna().any().any()
           for df in (left, right)):
        return ["invalid_pair_keys_or_context"]
    a, b = [df[columns].set_index(list(keys)).sort_index() for df in (left, right)]
    if not a.index.equals(b.index):
        return ["mismatched_keys"]
    return [f"mismatched_{key}" for key in equal if not a[key].equals(b[key])]


def split_check(train_end, label_end, fit_end, test_start):
    """Compare last training observation, last label and transform fit to the cutoff."""
    issues = []
    if pd.isna(test_start):
        return ["missing_test_start"]
    for key, value in (("train", train_end), ("label", label_end), ("preprocessing", fit_end)):
        if pd.isna(value) or pd.Timestamp(value) >= pd.Timestamp(test_start):
            issues.append(f"{key}_boundary")
    return issues


def execution_check(positions, returns, net, cost_rate, *, lag=1):
    """Reconstruct simple returns from targets. Initial position is cash.

    Cost is a decimal rate per unit of absolute position change, paid on the
    effective day. No compulsory terminal liquidation or dividend adjustment.
    """
    if not isinstance(lag, int) or lag < 1 or not np.isfinite(cost_rate) or cost_rate < 0:
        raise ValueError("Positive integer lag and nonnegative cost required")
    p = _array(positions)
    if lag >= len(p):
        raise ValueError("Insufficient history for the execution lag")
    r, observed = _array(returns, len(p)), _array(net, len(p))
    held = np.zeros_like(p)
    held[lag:] = p[:-lag]
    rebuilt = held * r - cost_rate * np.abs(np.diff(held, prepend=0.0))
    return [] if np.allclose(rebuilt, observed, atol=1e-10, rtol=0) else ["net_mismatch"]


def reproducibility_check(expected, observed):
    """Compare input, code, configuration, random seed and output fingerprints."""
    keys = set(expected) | set(observed)
    if not keys:
        return ["missing_lock"]
    return [f"lock_{key}" for key in sorted(keys)
            if key not in expected or key not in observed or expected[key] is None
            or expected[key] != observed[key]]


def run_suite():
    """Exercise production probes on 50 known mutations and negative controls.

    All fixtures are reproducible synthetic examples. No trading performance
    is inferred. Each detection is scored only against the relevant probe.
    """
    started = perf_counter()
    rng = np.random.default_rng(713)
    n = 120
    x = rng.normal(0, 0.013, n)
    f = pd.DataFrame({"date": pd.bdate_range("2020-01-02", periods=n),
                      "symbol": "SIM", "close": 100 * np.cumprod(1 + x),
                      "signal": rng.uniform(0.1, 0.9, n), "unused": rng.normal(size=n),
                      "fee": 0.0008, "lag": 1})
    cases = []

    def record(category, name, found, expected=True):
        cases.append(dict(category=category, name=name, expected=expected, detected=bool(found),
                          evidence=found))

    def temporal(name, predict, expected=True):
        probe = prefix_check(predict, f, [19, 43, 81, 101])
        record("leakage", name, probe["changed"], expected)

    for offset in (1, 2, 5, 20):
        temporal(f"lead_{offset}", lambda d: d.close.shift(-offset).fillna(0))
        temporal(f"forward_return_{offset}", lambda d: d.close.pct_change(offset).shift(-offset).fillna(0))
    for window in (3, 7, 15, 29):
        temporal(f"centered_{window}", lambda d: d.close.rolling(window, center=True, min_periods=1).mean())
        temporal(f"trailing_{window}", lambda d: d.close.rolling(window, min_periods=1).mean(), False)
    temporal("global_scale", lambda d: (d.close - d.close.min()) / (d.close.max() - d.close.min()))
    temporal("global_rank", lambda d: d.close.rank(pct=True))
    temporal("global_z", lambda d: (d.close - d.close.mean()) / d.close.std())
    temporal("future_fill", lambda d: d.close.where(d.index % 3 == 0).bfill().fillna(0))
    temporal("terminal_price", lambda d: d.close / d.close.iloc[-1])
    for key in ("train", "label", "preprocessing"):
        limits = dict(train=59, label=76, preprocessing=59)
        limits[key] = 80
        record("leakage", f"{key}_overlap", split_check(*limits.values(), 80))
    record("leakage", "purged_split", split_check(59, 76, 59, 80), False)

    signal = f.signal.to_numpy()
    wrong_positions = {
        "single_row_normalization": np.full(n, 0.5),
        "all_cash": np.zeros(n), "all_in": np.ones(n),
        "stale_position": signal[0].repeat(n), "rounded_score": np.floor(signal),
        "saturation": np.tanh(1e4 * signal), "underflow": signal * 1e-14,
        "short_leak": signal - 0.5, "unbounded": signal * 2,
    }
    for name, positions in wrong_positions.items():
        record("behavior", name, behavior_check(positions, signal))
    for name, column, expected in (("ignored_feature", "unused", True), ("active_feature", "signal", False)):
        effect = feature_check(lambda d: d.signal, f, [column])[column]
        record("behavior", name, effect < 1e-9, expected)
    record("behavior", "passive", behavior_check(np.ones(n), allow_constant=True), False)
    record("behavior", "varying", behavior_check(signal, signal), False)

    held = f.signal.shift().fillna(0)
    prev = held.shift().fillna(0)
    turnover = (held - prev).abs()
    gross = held * x
    fee = turnover * 0.0008
    valid = gross - fee
    errors = {
        "same_day": f.signal * x - fee, "extra_lag": prev * x - fee,
        "gross_only": gross, "double_cost": gross - 2 * fee, "fee_rebate": gross + fee,
        "missing_entry_cost": gross - fee.where(f.index != 1, 0),
        "cost_before_trade": gross - fee.shift(-1).fillna(0),
        "signed_cost": gross - (held - prev) * 0.0008,
        "flat_commission": gross - 0.0008, "percent_units": gross * 100 - fee,
    }
    for name, net in errors.items():
        record("execution", name, execution_check(signal, x, net, 0.0008))
    record("execution", "aligned_net", execution_check(signal, x, valid, 0.0008), False)
    record("execution", "zero_fee", execution_check(signal, x, gross, 0), False)

    for name, right in {
        "partial_universe": f.iloc[:-1], "wrong_asset": f.assign(symbol="OTHER"),
        "repeated_key": pd.concat([f, f.iloc[:1]]), "offset_dates": f.assign(date=f.date + pd.Timedelta(1, "D")),
        "other_cost": f.assign(fee=0.001), "other_lag": f.assign(lag=2),
    }.items():
        record("comparison", name, paired_check(f, right, equal=["fee", "lag"]))
    record("comparison", "shuffled_pairs", paired_check(f, f.iloc[::-1], equal=["fee", "lag"]), False)
    record("comparison", "negative_price", quality_check(f.assign(close=-f.close)))
    record("comparison", "price_error", quality_check(f.assign(close=f.close.mask(f.index == 30, 9999))))
    record("comparison", "clean_data", quality_check(f), False)
    lock = dict(seed=42, code="v1", data="snapshot-a")
    record("comparison", "new_seed", reproducibility_check(lock, dict(lock, seed=11)))
    record("comparison", "changed_source", reproducibility_check(lock, dict(lock, data="snapshot-b")))
    record("comparison", "same_lock", reproducibility_check(lock, lock), False)

    tp, fp, tn, fn = (sum(c["detected"] == d and c["expected"] == e for c in cases)
                      for d, e in ((True, True), (True, False), (False, False), (False, True)))
    return dict(tp=tp, fp=fp, tn=tn, fn=fn, cases=cases, seconds=perf_counter() - started,
                recall=tp / (tp + fn), false_positive_rate=fp / (fp + tn),
                false_negative_rate=fn / (fn + tp), dataset="synthetic_mutations_v1")
