"""Next-open simulator shared by immutable post-hoc replays and paper observations."""
from __future__ import annotations

import math
import statistics
from collections import Counter
from datetime import datetime
from pathlib import Path

import numpy as np

from .forward_data import (BPS, MARKETS, MODELS, ROOT, archive, bars, check_signal, encoded,
                           fetch, freeze, joined, load, sha, targets)


def mark(holding, target, previous_close, opening, closing, cost_bps):
    """Mark overnight holdings then rebalance at the next open, paying once on trades.

    A missing target means hold shares without rebalancing. Target is a fraction
    of post-fee NAV, so a 100% weight never borrows to fund its own purchase.
    """
    if not 0 <= holding <= 1 or (target is not None and not 0 <= target <= 1):
        raise ValueError("weight outside [0,1]")
    if not all(math.isfinite(p) and p > 0 for p in (previous_close, opening, closing)):
        raise ValueError("invalid mark")
    k = cost_bps / 10_000
    if not 0 <= k < 1:
        raise ValueError("invalid cost")
    evening = 1 - holding + holding * opening / previous_close
    old = holding * opening / previous_close / evening
    target = old if target is None else target
    traded = abs(target - old) / (1 + (k if target >= old else -k) * target)
    day = 1 - target + target * closing / opening
    return {"net": evening * (1 - k * traded) * day - 1,
            "position": target * closing / opening / day,
            "cost": k * traded * evening, "turnover": traded}


def simulate(df, y, start, bps):
    held = 0.
    history = []
    for i in range(start, len(df)):
        row = mark(held, float(y[i-1]), float(df.close.iat[i-1]),
                   float(df.open.iat[i]), float(df.close.iat[i]), bps)
        held = row["position"]
        history.append({"date": str(df.date.iat[i].date()), "signal": str(df.date.iat[i-1].date()),
                        "target": float(y[i-1]), **row})
    return history


def stats(history):
    nav = np.cumprod([1., *(r["net"] + 1 for r in history)])
    return {"days": len(history), "net_return": float(nav[-1] - 1),
            "drawdown": float((nav / np.maximum.accumulate(nav) - 1).min())}


def version():
    names = ["core/indicators.py", "core/baselines.py", "core/signals.py", "core/backtest.py",
             "core/market_rules.py", "yince/forward_data.py", "yince/forward_sim.py"]
    return {name: sha((ROOT / name).read_bytes()) for name in names}


def replay_instrument(folder, arch, symbol, offline):
    market = arch["market"]
    path = folder / "feeds" / f"{market}-{symbol}.json"
    unavailable = path.with_suffix(".excluded.json")
    if unavailable.exists():
        raise ValueError(load(unavailable)["reason"])
    if offline and not path.exists():
        raise ValueError("no saved feed")
    try:
        feed = load(path) if path.exists() else fetch(market, symbol)
        prices = bars(feed, datetime.fromisoformat(feed["observed_at"]))
    except ValueError as exc:
        if not path.exists() and not offline:
            freeze(unavailable, {"reason": str(exc)})
        raise
    if (feed["market"], feed["symbol"]) != (market, symbol):
        raise ValueError("wrong instrument")
    feed_hash = freeze(path, feed)
    z, scale = joined(arch, symbol, prices)
    freeze_day = datetime.fromisoformat(arch["archived"])
    if freeze_day.timestamp() >= z.date.iat[arch["window"]].tz_localize(MARKETS[market]).replace(
            hour=9, minute=30).timestamp():
        raise ValueError("first post-freeze open predates archive")
    inputs = {"feed_sha256": feed_hash, "snapshot_sha256": arch["hashes"][symbol],
              "price_link_scale": scale, "archive_code": arch["code"], "archive_time": arch["archived"],
              "market": market, "symbol": symbol, "cost_bps": BPS[market], "models": {}}
    models = []
    for model in MODELS:
        params = arch["params"][symbol, model]
        signal = targets(z, model, params)
        checks = check_signal(arch, symbol, model, z, signal)
        history = simulate(z, signal.to_numpy(), arch["window"], BPS[market])
        historical = simulate(z.iloc[:arch["window"]], signal.to_numpy(),
                              arch["window"] - len(history), BPS[market])
        if model == "naive":
            baseline = stats(history)["net_return"]
        inputs["models"][model] = {**checks, "params": params, "daily": history}
        models.append({"market": market, "symbol": symbol, "model": model,
                       "start": history[0]["date"], "end": history[-1]["date"],
                       **stats(history), "baseline_return": baseline,
                       "pre_freeze_return": stats(historical)["net_return"]})
    return inputs, models


def summarize(rows):
    result = []
    for market in MARKETS:
        for model in MODELS:
            sample = [r for r in rows if r["market"] == market and r["model"] == model]
            if sample:
                excess = [r["net_return"] - r["baseline_return"] for r in sample]
                result.append({"market": market, "model": model, "symbols": len(sample),
                               "median_return": statistics.median(r["net_return"] for r in sample),
                               "median_excess": statistics.median(excess),
                               "beat_rate": sum(e > 0 for e in excess) / len(sample)})
    return result


def replay(folder: Path, offline=False):
    """Commit one August replay cohort per code and feed version. No silent overwrites."""
    origins, instruments, errors = {}, {}, []
    for market in MARKETS:
        try:
            arch = archive(market)
        except (ValueError, OSError, KeyError) as exc:
            errors.append(f"{market}: archive {type(exc).__name__}")
            continue
        origins[market] = arch
        for symbol in arch["hashes"]:
            try:
                instruments[market, symbol] = replay_instrument(folder, arch, symbol, offline)
            except (KeyError, ValueError, OSError, IndexError, TypeError) as exc:
                reason = str(exc)[:180] if isinstance(exc, ValueError) else type(exc).__name__
                errors.append(f"{market} {symbol}: {reason}")
    # Identical calendars, costs and number of model records within each market.
    models, selected = [], {}
    for market in origins:
        dates = {s: tuple(r["date"] for r in evidence["models"]["naive"]["daily"])
                 for (m, s), (evidence, _) in instruments.items() if m == market}
        if not dates:
            continue
        common = Counter(dates.values()).most_common(1)[0][0]
        for symbol, sessions in dates.items():
            if sessions != common:
                errors.append(f"{market} {symbol}: different session calendar")
                continue
            evidence, rows = instruments[market, symbol]
            models.extend(rows)
            selected[f"{market}-{symbol}"] = evidence
    status = ("partial" if errors else "ready") if models else "unavailable"
    summary = {"status": status, "models": models, "excluded": errors,
               "aggregate": summarize(models), "kind": "post_hoc",
               "protocol": "Archived target signals. Next open, fees once. No intraday stops."}
    bundle = {"summary": summary, "code": version(), "evidence": selected}
    fingerprint = sha(encoded(bundle))
    freeze(folder / "evidence" / f"{fingerprint}.json", bundle)
    return {**summary, "id": fingerprint}
