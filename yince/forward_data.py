"""Frozen August inputs and independent daily price snapshots for paper research."""
from __future__ import annotations

import csv
import hashlib
import inspect
import json
import re
import time
from datetime import datetime, timezone
from pathlib import Path
from zoneinfo import ZoneInfo

import numpy as np
import pandas as pd
import requests

from core.backtest import simulate_strategy
from core.baselines import mean_target_position
from core.indicators import add_indicators
from core.market_rules import MarketExecutionConfig
from core.signals import compute_signals

ROOT = Path(__file__).resolve().parents[1]
OUTPUTS = ROOT / "model-test" / "outputs"
HOME = OUTPUTS / "yince" / "forward"
MARKETS = {"US": "America/New_York", "CN_A": "Asia/Shanghai"}
MODELS = ("naive", "mean", "sm", "sm_bayesian")
LIVE = {"US": ("AAPL", "NVDA"), "CN_A": ("000001", "600028")}
BPS = {"US": 3, "CN_A": 8}
OHLC = ["open", "close", "high", "low"]
SOURCE = "https://web.ifzq.gtimg.cn/appstock/app/"
NASDAQ = set("AAPL AMAT AMD AMZN APP ASML AVGO COST GOOGL GOOG HON INTC INTU ISRG LRCX MSFT MU NFLX NVDA PLTR QCOM RUBI SBUX SHOP TMUS TSLA WMT".split())


def encoded(obj) -> bytes:
    return json.dumps(obj, sort_keys=True, ensure_ascii=False, separators=(",", ":"), allow_nan=False).encode()


def sha(raw: bytes) -> str:
    return hashlib.sha256(raw).hexdigest()


def load(path):
    return json.loads(path.read_bytes())


def freeze(path: Path, value) -> str:
    """Content must remain byte-identical when an input is reused."""
    data = encoded(value)
    path.parent.mkdir(parents=True, exist_ok=True)
    try:
        with path.open("xb") as f:
            f.write(data)
    except FileExistsError:
        if path.read_bytes() != data:
            raise ValueError(f"immutable input mismatch: {path.name}")
    return sha(data)


def ticker_codes(market, symbol):
    if market == "CN_A" and re.fullmatch("[036][0-9]{5}", symbol):
        return [("sh" if symbol.startswith("6") else "sz") + symbol]
    if market == "US" and re.fullmatch("[A-Z]{1,6}", symbol):
        suffixes = (".OQ", ".N") if symbol in NASDAQ else (".N", ".OQ")
        return ["us" + symbol + ext for ext in suffixes]
    raise ValueError("unsupported exchange or symbol")


def fetch(market: str, symbol: str, count=300):
    """Only public daily bars, no query carrying project data or account identity."""
    url = SOURCE + ("us" if market == "US" else "") + "fqkline/get"
    attempts = []
    for code in ticker_codes(market, symbol):
        for attempt in range(2):
            try:
                response = requests.get(url, params={"param": f"{code},day,,,{count},qfq"},
                                        timeout=(4, 10), headers={"User-Agent": "Mozilla/5.0"})
                response.raise_for_status()
                payload = response.json()
                item = payload["data"][code]
                rows = item.get("qfqday", [])
                if len(rows) < 80:
                    attempts.append(f"{code} no adjusted bars")
                    break
                quote = item.get("qt", {}).get(code, [])
                if len(quote) > 2 and str(quote[2]).split(".")[0] != symbol:
                    raise ValueError("ticker does not match response")
                return {"source": "Tencent daily qfq", "code": code, "market": market,
                        "symbol": symbol, "observed_at": datetime.now(timezone.utc).isoformat(),
                        "rows": [r[:6] for r in rows]}
            except (requests.RequestException, KeyError, ValueError, TypeError, AttributeError) as exc:
                attempts.append(f"{code} {type(exc).__name__}")
                if not attempt:
                    time.sleep(0.5)
    raise ValueError(", ".join(attempts))


def bars(feed, now):
    """Validate the source before using it. Filter unfinished sessions in local time."""
    market = feed["market"]
    if feed["code"] not in ticker_codes(market, feed["symbol"]):
        raise ValueError("market / symbol mismatch")
    df = pd.DataFrame(feed["rows"], columns=["date", *OHLC, "volume"])
    df["date"] = pd.to_datetime(df.date, format="%Y-%m-%d", errors="raise")
    if (df.date.isna().any() or df.date.duplicated().any() or not df.date.is_monotonic_increasing
            or (df.date.dt.weekday > 4).any()):
        raise ValueError("invalid order, duplicate or weekend session")
    local = now.astimezone(ZoneInfo(MARKETS[market]))
    if (df.date.dt.date > local.date()).any():
        raise ValueError("future bar")
    if local.hour < (17 if market == "US" else 16):
        df = df[df.date.dt.date < local.date()].copy()
    for col in [*OHLC, "volume"]:
        df[col] = pd.to_numeric(df[col], errors="raise").astype(float)
    if market == "CN_A":
        df["volume"] *= 100
    if len(df) < 80 or not np.isfinite(df[[*OHLC, "volume"]]).all().all():
        raise ValueError("insufficient or non-finite data")
    if ((df[OHLC] <= 0).any().any() or (df.low > df[["open", "close"]].min(axis=1)).any()
            or (df.high < df[["open", "close"]].max(axis=1)).any() or (df.volume <= 0).any()):
        raise ValueError("invalid OHLC or volume")
    if (df.close.pct_change().abs() > 0.65).any():
        raise ValueError("daily jump >65% requires manual review")
    return df


def archive(market):
    root = OUTPUTS / f"full_{market.lower()}_deans_60"
    manifest = load(root / "data_manifest.json")
    cfg = load(root / "config_snapshot.json")
    if (manifest["market"] != market or cfg["market"] != market or cfg["adjust"] != "qfq"
            or cfg["commission_bps"] + cfg["slippage_bps"] != BPS[market]):
        raise ValueError("unsupported August protocol")
    files = {r["symbol"]: r["sha256"] for r in manifest["universe"]["files"]}
    with (root / "runs.csv").open(encoding="utf-8-sig", newline="") as handle:
        params = {(r["symbol"], r["model_id"]): json.loads(r["params_snapshot_json"])
                  for r in csv.DictReader(handle) if r["window_id"] == "main"
                  and r["status"] == "success" and r["model_id"] in MODELS}
    return {"root": root, "hashes": files, "params": params, "market": market,
            "last": manifest["data"]["end"], "archived": manifest["generated_at"],
            "code": manifest["code_version"], "window": cfg["main_window_days"],
            "bps": [cfg["commission_bps"], cfg["slippage_bps"]]}


def joined(arch, symbol, prices):
    """Leave frozen history intact. Chain forward-adjusted OHLC at the common close."""
    path = arch["root"] / "data_snapshot" / f"{symbol}_daily.csv"
    if sha(path.read_bytes()) != arch["hashes"][symbol]:
        raise ValueError("frozen OHLCV checksum changed")
    old = pd.read_csv(path, parse_dates=["date"], dtype={"symbol": str}).tail(arch["window"])
    if (not old.symbol.eq(symbol).all() or not old.market.eq(arch["market"]).all()
            or not old.adjust.eq("qfq").all() or len(old) != arch["window"]):
        raise ValueError("frozen data identity or length mismatch")
    end = pd.Timestamp(arch["last"])
    if old.date.iat[-1] != end or end not in prices.date.values:
        raise ValueError("no matching archive end in daily feed")
    overlap = old[["date", "close"]].merge(prices[["date", "close"]], on="date").tail(20)
    err = (overlap.close_x.pct_change() - overlap.close_y.pct_change()).abs()
    if len(overlap) < 15 or err.max() > 0.03 or err.median() > 0.005:
        raise ValueError("overlap returns do not match archived instrument")
    scale = float(overlap.close_x.iat[-1] / overlap.close_y.iat[-1])
    new = prices[prices.date > end].copy()
    if new.empty or (new.date.iat[0] - end).days > 7:
        raise ValueError("missing first new sessions")
    new[OHLC] *= scale
    cols = ["date", *OHLC, "volume"]
    return pd.concat([old[cols], new[cols]], ignore_index=True), scale


def targets(df, model, params):
    if model == "naive":
        return pd.Series(1., index=df.index)
    if model == "mean":
        return mean_target_position(df)
    if model not in ("sm", "sm_bayesian"):
        raise ValueError("unknown model")
    def kwargs(fn):
        return {k: params[k] for k in inspect.signature(fn).parameters if k in params}
    out = compute_signals(add_indicators(df, **kwargs(add_indicators)), **kwargs(compute_signals))
    return out.target_position


def check_signal(arch, symbol, model, df, target):
    """Check the original 378-day decision trace before post-freeze reconstruction."""
    folder = arch["root"] / "artifacts" / symbol / "main" / model
    path = folder / "daily.csv"
    if not path.exists() and arch["market"] == "US" and model == "mean":
        # US Mean has no daily.csv. Check net returns against the archived engine.
        path = folder / "returns.csv"
        d = pd.read_csv(path, parse_dates=["date"])
        z = df.assign(target_position=target, atr=np.nan).iloc[:arch["window"]].tail(len(d))
        out = simulate_strategy(z, execution_config=MarketExecutionConfig("US", *arch["bps"]),
                                stop_loss_mult=0., take_profit_mult=0.)
        residual = out.strategy_return.to_numpy() - d.strategy_return.to_numpy()
    else:
        d = pd.read_csv(path, parse_dates=["date"])
        residual = target.iloc[:arch["window"]].tail(len(d)).to_numpy() - d.target_position.to_numpy()
    expected = df.date.iloc[:arch["window"]].tail(len(d)).to_numpy()
    if (len(d) != 378 or not np.array_equal(expected, d.date.to_numpy())
            or not np.allclose(residual, 0., atol=1e-9, rtol=0.)):
        raise ValueError(f"{model}: archived signal not reproduced")
    return {"check": path.name, "source_sha256": sha(path.read_bytes()), "rows": len(d),
            "max_error": float(np.max(np.abs(residual)))}
