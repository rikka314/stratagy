"""Versioned research inputs. Never download on a benchmark run."""
from pathlib import Path
import json
from hashlib import sha256
import numpy as np
import pandas as pd

ROOT = Path(__file__).resolve().parents[1]
OUTPUT = ROOT / "model-test" / "outputs" / "yince"
FIELDS = ["open", "high", "low", "close", "volume"]
RATES = {"US": .0003, "CN_A": .0008}


def digest(path):
    return sha256(Path(path).read_bytes()).hexdigest()


def bars(df):
    frame = df.copy()
    if "date" in frame:
        frame = frame.set_index("date")
    if not isinstance(frame.index, pd.DatetimeIndex) and pd.api.types.is_numeric_dtype(frame.index):
        raise ValueError("date column or datetime index required")
    frame.index = pd.to_datetime(frame.index, errors="raise")
    idx = frame.index
    if idx.hasnans or idx.has_duplicates or not idx.is_monotonic_increasing:
        raise ValueError("invalid or unordered dates")
    x = frame[FIELDS].astype(float)
    if not np.isfinite(x).all().all() or (x.iloc[:, :4] <= 0).any().any() or (x.volume < 0).any():
        raise ValueError("invalid prices or volumes")
    return x.rename_axis("date")


def demo():
    """Three simulated paths with regime changes. Seeded, redistributable and offline."""
    index = pd.bdate_range("2020-01-02", periods=630)
    rng = np.random.default_rng(314)
    frames = {}
    for name in ["SIM-A", "SIM-B", "SIM-C"]:
        drift = .001 * np.sin(np.arange(len(index)) / 45)
        close = 100 * np.exp((rng.normal(0, .015, len(index)) + drift).cumsum())
        op = np.r_[100, close[:-1]] * np.exp(rng.normal(0, .006, len(index)))
        frames[name] = bars(pd.DataFrame(dict(open=op, high=np.maximum(close, op)*1.01,
            low=np.minimum(close, op)*.99, close=close, volume=rng.integers(1e5, 1e6, len(index))), index))
    return frames


def snapshots(market, base=None):
    folder = Path(base or OUTPUT.parent) / f"full_{market.lower()}_deans_60"
    manifest = json.loads((folder / "data_manifest.json").read_text(encoding="utf-8-sig"))
    items = manifest["universe"]["files"]
    if manifest["market"] != market or len(items) != 60:
        raise ValueError("unexpected market or universe size")
    frames, hashes = {}, {}
    for item in items:
        name = item["symbol"]
        if not name.replace(".", "").replace("-", "").isalnum() or name in frames:
            raise ValueError(f"invalid symbol {name}")
        src = folder / "data_snapshot" / f"{name}_daily.csv"
        if digest(src) != item["sha256"]:
            raise ValueError(f"snapshot mismatch: {name}")
        raw = pd.read_csv(src, dtype={"symbol": str})
        if not raw.symbol.eq(name).all() or not raw.market.eq(market).all():
            raise ValueError(f"identity mismatch: {name}")
        frames[name] = raw.set_index("date")[FIELDS]
        hashes[name] = item["sha256"]
    if set(hashes) != set(manifest["universe"]["symbols"]):
        raise ValueError("universe mismatch")
    calendar = pd.DatetimeIndex(sorted(set().union(*(f.index for f in frames.values())))[-1260:])
    result = {}
    for name, df in frames.items():
        df.index = pd.to_datetime(df.index)
        result[name] = bars(df.loc[df.index.isin(calendar)])
    return result, hashes

