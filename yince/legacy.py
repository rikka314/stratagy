"""Forensic reproduction of the frozen CN_A study and a separate, paired replay."""

from __future__ import annotations

import argparse
from dataclasses import asdict
from hashlib import sha256
from importlib.metadata import version
import json
from pathlib import Path
from tempfile import TemporaryDirectory

import numpy as np
import pandas as pd

from core.composite_cn_a import CNCompositeWeights, fit_cn_composite_model, map_score_to_long_only_position
from core.factor_pipeline import FactorPipeline
from . import audit
from .data import OUTPUT, ROOT, digest


CONFIG = ROOT / "model-test/configs/composite_cn_a.json"
ARCHIVE_CONFIG = "c3e3c84bb80e5208dfce6cc4571eaa028241b66f45b149526885973241810829"
# Byte fingerprints observed during the forensic review, independent of mutable
# manifests. These attest to replay identity, not original market-data quality.
ARCHIVE = {
    "composite_daily.parquet": "8551e25c433786ef181a87a4b3a575b889ee5ac8d8903988656adb77dd71219d",
    "cn_a_factor_panel.parquet": "7c8258d1462362f8c21ea45d24c7506da99c48aa45d894bd19975084c5ed5beb",
    "baseline_fold_summary.csv": "ffa553b8d4a4be513896e38e23373228071f70ba398dbe962f6ebf5ed97ca038",
    "composite_fold_summary.csv": "880f8b241073ead6ab2841b9aace3fd51668e41f98e7190c59748d419b166bb8",
    "composite_weights_by_fold.json": "51111e1bd4caaa3eb76b96eeec89760cfaa2f1dd0411fcd158e86330ebebf616",
}
KEYS = ["symbol", "fold_id"]


def _load(path):
    return json.loads(path.read_text(encoding="utf-8-sig"))


def _write(path, payload):
    path.write_text(json.dumps(payload, indent=2, ensure_ascii=False, allow_nan=False), encoding="utf8")


def _source(config):
    if (config["market"] != "CN_A" or not config["universe"].replace("_", "").isalnum()
            or config["horizon_days"] < 1 or config["position_policy"] != "long_only"):
        raise ValueError("Expected a long-only CN_A research configuration")
    base = OUTPUT.parent / config["universe"]
    manifest = _load(base / "data_manifest.json")
    data = manifest["data"]
    frames, entries = {}, []
    for item in manifest["universe"]["files"]:
        symbol = item["symbol"]
        if not (len(symbol) == 6 and symbol.isdigit()) or symbol in frames:
            raise ValueError(f"Invalid symbol {symbol}")
        path = base / "data_snapshot" / f"{symbol}_daily.csv"
        entry = dict(symbol=symbol, sha256=digest(path), size_bytes=path.stat().st_size)
        if any(item[k] != v for k, v in entry.items()):
            raise ValueError(f"Snapshot mismatch for {symbol}")
        entries.append(entry)
        frame = pd.read_csv(path, parse_dates=["date"], dtype={"symbol": str})
        if (not frame.symbol.eq(symbol).all() or not frame.market.eq("CN_A").all()
                or not frame.adjust.eq(data["adjustment"]).all()):
            raise ValueError(f"Identity mismatch for {symbol}")
        frames[symbol] = frame
    actual = sha256(json.dumps(entries, ensure_ascii=False, sort_keys=True).encode()).hexdigest()
    lock = config["source_lock"]
    if (manifest["market"] != "CN_A" or data["snapshot_sha256"] != actual
            or actual != lock["universe_snapshot_sha256"]
            or len(frames) != lock["expected_symbol_count"]
            or set(frames) != set(manifest["universe"]["symbols"])):
        raise ValueError("Frozen snapshot or universe mismatch")
    return frames, {**data, "manifest_sha256": digest(base / "data_manifest.json")}


def _global_scale(df):
    # Historical batch mapping used only to reproduce the defect.
    x = df.score
    return (x - x.min()) / (x.max() - x.min()) if x.max() > x.min() else x * 0 + 0.5


def _sharpe(net):
    std = net.std(ddof=1)
    return float(net.mean() / std * np.sqrt(252)) if std > 0 else 0.0


def _forensics(config, frames, dest):
    base = OUTPUT.parent / "composite_cn_a"
    frozen = {name: digest(base / name) for name in ARCHIVE}
    if gaps := audit.reproducibility_check(ARCHIVE, frozen):
        raise ValueError(f"Historical inputs changed: {gaps}")
    weights = {item["fold_id"]: item["weights"]
               for item in _load(base / "composite_weights_by_fold.json")}
    daily = pd.read_parquet(base / "composite_daily.parquet")
    panel = pd.read_parquet(base / "cn_a_factor_panel.parquet",
                            columns=["date", "symbol", *config["factor_panel"]["technical_factors"]])
    daily = daily.merge(panel, on=["date", "symbol"], how="left", validate="one_to_one")
    summary = pd.read_csv(base / "composite_fold_summary.csv", dtype={"symbol": str}).set_index(KEYS)
    baseline = pd.read_csv(base / "baseline_fold_summary.csv", dtype={"symbol": str})
    pairs = set(summary.index)
    for _, group in baseline.groupby("strategy"):
        pairs &= set(group.set_index(KEYS).index)
    rows = []
    for (symbol, fold), g in daily.groupby(KEYS):
        g = g.sort_values("date")
        w = CNCompositeWeights(weights[fold], None, "ridge", [fold], "CN_A", "long_only", "archived")
        if not np.allclose(w.compute_score(g), g.score, rtol=0, atol=1e-12):
            raise ValueError(f"Archived scores cannot be reconstructed for {symbol}/{fold}")
        close = frames[symbol].set_index("date").loc[g.date].close
        half = close.pct_change(fill_method=None) * 0.5
        observed = g.strategy_return.to_numpy()
        if not np.isnan(observed[0]) or not np.isfinite(observed[1:]).all():
            raise ValueError("Unexpected missing return in frozen source")
        err = np.abs(half.iloc[1:].to_numpy() - observed[1:]).max()
        sharpe = _sharpe(half.fillna(0))
        saved = summary.at[(symbol, fold), "sharpe_ratio"]
        probe = audit.prefix_check(_global_scale, g, [len(g) // 2])
        fixed = audit.prefix_check(lambda d: map_score_to_long_only_position(d.score), g, [len(g) // 2])
        if fixed["changed"]:
            raise ValueError("Replacement mapping rewrites historical targets")
        rows.append(dict(symbol=symbol, fold_id=fold, half_sharpe=sharpe,
                         sharpe_error=abs(sharpe - saved), daily_error=err,
                         extreme_moves=int((half.abs() > 0.25).sum()),
                         fixed_changed=fixed["changed"], **probe))
    proof = pd.DataFrame(rows)
    proof.to_csv(dest / "archive_check.csv", index=False)
    return dict(
        archive_hashes=frozen, rows=len(daily), groups=len(proof), fixed_positions=int(daily.position.eq(0.5).sum()),
        unique_scores=int(daily.score.nunique()), matched_groups=len(pairs),
        max_return_error=float(proof.daily_error.max()), fixed_half_mean_sharpe=float(proof.half_sharpe.mean()),
        max_sharpe_error=float(proof.sharpe_error.max()), extreme_moves=int(proof.extreme_moves.sum()),
        changed_prefix=int(proof.changed.sum()), checked_prefix=int(proof.checked.sum()),
        replacement_changed_prefix=int(proof.fixed_changed.sum()),
        changed_groups=int(proof.changed.gt(0).sum()), archived_attribution="withdrawn",
    )


def _technical(frame):
    # Rebuild from OHLCV. Frozen factor values only enter the forensic check.
    pipeline = FactorPipeline()
    x = pipeline._compute_layer1_trend_momentum(frame.copy())
    x = pipeline._compute_layer2_mean_reversion(x)
    return pipeline._compute_layer3_risk_volume(x)


def _panel(config, frames, bounds):
    cols = config["factor_panel"]["technical_factors"]
    sections = []
    checked = 0
    for symbol, frame in frames.items():
        window = frame[frame.date.between(bounds["start"], bounds["end"])].reset_index(drop=True)
        if errors := audit.quality_check(window):
            raise ValueError(f"Invalid source for {symbol}: {errors}")
        n = len(window) // 2
        full = _technical(window)
        short = _technical(window.iloc[:n])
        if not np.allclose(full.iloc[:n][cols], short[cols], atol=1e-9, rtol=0, equal_nan=True):
            raise ValueError(f"Historical technical factors changed for {symbol}")
        checked += int(short[cols].notna().sum().sum())
        sections.append(full)
    return pd.concat(sections, ignore_index=True), checked


def _train(train, cols, horizon, fold, test_start):
    groups = train.groupby("symbol", sort=False)
    # Signal after t close, simulated execution at next observed open.
    labels = groups.open.shift(-1-horizon) / groups.open.shift(-1) - 1
    end_dates = groups.date.shift(-1-horizon)
    valid = train[cols].notna().all(axis=1) & labels.notna()
    data = train[valid]
    end = end_dates[valid].max()
    if data.empty or audit.split_check(data.date.max(), end, data.date.max(), test_start):
        raise ValueError(f"Invalid training boundary {fold}")
    model = fit_cn_composite_model(data, labels[valid], factor_cols=cols,
                                   train_folds=[fold], method="ridge", alpha=1.0)
    return model, {"n_train": len(data), "fit_end": str(data.date.max().date()),
                   "label_end": str(end.date()), "test_start": str(test_start.date())}


def _sizing(frame, model):
    return map_score_to_long_only_position(model.compute_score(frame), score_bounds=model.score_bounds)


def _replay_group(frame, model, rate, fold):
    """All methods receive the same bars, next-open lag, turnover and cost."""
    probe = audit.prefix_check(lambda f: _sizing(f, model), frame, cuts=[len(frame) // 2])
    if probe["changed"]:
        raise ValueError("Historical targets changed in corrected replay")
    # SM and FSM here are the *archived study's* short momentum rules.
    momentum = frame.mom_short_z.gt(0)
    targets = pd.DataFrame({
        "composite_only": _sizing(frame, model),
        "sm": momentum.astype(float),
        "fsm": (momentum & frame.volume_ratio_rank.gt(0.5)).astype(float),
        "fixed_half": 0.5, "buy_hold": 1.0,
    }, index=frame.index)
    held = targets.shift(1, fill_value=0)
    turnover = (held - held.shift(1, fill_value=0)).abs()
    # Accrual from this open to the following open. Mark at the last open;
    # no unobserved interval, forced liquidation or final order.
    held.iloc[-1] = held.iloc[-2]
    turnover.iloc[-1] = 0.0
    returns = (frame.open.shift(-1) / frame.open - 1).fillna(0)
    net = held.mul(returns, axis=0) - turnover * rate
    daily = frame[["date", "symbol", "open"]].copy()
    daily["fold_id"] = fold
    daily["score"] = model.compute_score(frame)
    daily["open_return"] = returns
    stats = []
    for name, p in targets.items():
        # Do not place a last-day order with no following mark.
        orders = p.to_numpy(copy=True)
        orders[-2:] = orders[-3]
        if audit.execution_check(orders, returns, net[name], rate):
            raise ValueError(f"Execution mismatch {name}/{fold}")
        daily[f"{name}_target"] = p
        daily[f"{name}_position"] = held[name]
        daily[f"{name}_turnover"] = turnover[name]
        daily[f"{name}_net"] = net[name]
        r = net[name]
        nav = (1 + r).cumprod()
        stats.append(dict(
            strategy=name, fold_id=fold, symbol=frame.symbol.iloc[0], n_days=len(r),
            first=str(frame.date.min().date()), last=str(frame.date.max().date()), cost_rate=rate,
            sharpe_ratio=_sharpe(r), total_return=float(nav.iat[-1] - 1),
            max_drawdown=float((nav / nav.cummax().clip(lower=1) - 1).min()),
            avg_position=float(held[name].mean()), avg_turnover=float(turnover[name].mean()),
            total_cost=float(turnover[name].sum() * rate), target_std=float(p.std()),
        ))
    return daily, stats, probe


def _correct(config, frames, bounds, dest):
    panel, feature_checks = _panel(config, frames, bounds)
    columns = config["factor_panel"]["technical_factors"]
    horizon = config["horizon_days"]
    rate = (config["execution"]["commission_bps"] + config["execution"]["slippage_bps"]) / 10000
    days = np.array_split(np.sort(panel.date.unique()), 4)
    stats, outputs, models = [], [], []
    checks = changes = 0
    for i, dates in enumerate(days[1:], 1):
        fold = f"fold_{i:02d}"
        cutoff = np.concatenate(days[:i])[-horizon]
        train = panel[panel.date < cutoff]
        model, boundary = _train(train, columns, horizon, fold, pd.Timestamp(dates[0]))
        models.append(dict(fold_id=fold, **boundary, model=asdict(model)))
        test = panel[panel.date.isin(dates)]
        if test[columns].isna().any().any() or test.symbol.nunique() != len(frames):
            raise ValueError(f"Insufficient coverage {fold}")
        for _, frame in test.groupby("symbol"):
            daily, rows, probe = _replay_group(frame, model, rate, fold)
            checks += probe["checked"]
            changes += probe["changed"]
            outputs.append(daily)
            stats.extend(rows)
    metrics = pd.DataFrame(stats)
    reference = metrics[metrics.strategy.eq("fixed_half")]
    comparison = {}
    for name, g in metrics.groupby("strategy"):
        if audit.paired_check(reference, g, KEYS, ["n_days", "first", "last", "cost_rate"]):
            raise ValueError(f"Unpaired comparison for {name}")
        comparison[name] = dict(
            groups=len(g), mean_sharpe=float(g.sharpe_ratio.mean()),
            median_sharpe=float(g.sharpe_ratio.median()), mean_drawdown=float(g.max_drawdown.mean()),
            mean_turnover=float(g.avg_turnover.mean()), mean_exposure=float(g.avg_position.mean()),
            constant_groups=int(g.target_std.le(1e-9).sum()),
        )
    if comparison["composite_only"]["constant_groups"]:
        raise ValueError("Constant corrected Composite targets")
    _write(dest / "models.json", models)
    metrics.to_csv(dest / "paired_metrics.csv", index=False)
    pd.concat(outputs, ignore_index=True).to_parquet(dest / "paired_daily.parquet", index=False)
    return dict(comparison=comparison, corrected_groups=len(reference), corrected_rows=int(reference.n_days.sum()),
                corrected_changed_prefix=changes, corrected_checked_prefix=checks,
                technical_cells_checked=feature_checks, source_window=[bounds["start"], bounds["end"]],
                universe_size=len(frames), horizon=horizon, rate=rate, mode="retrospective_diagnostic",
                snapshot_sha256=bounds["snapshot_sha256"], source_manifest_sha256=bounds["manifest_sha256"])


def _code():
    return {file.name: digest(file) for file in (
        Path(__file__), Path(audit.__file__), ROOT / "core/composite_cn_a.py",
        ROOT / "core/factor_pipeline.py", ROOT / "yince/data.py")}


def run(config_path=CONFIG, *, output_subdir="legacy", corrected_only=False):
    """Rebuild the paired experiment without writing inside historical directories."""
    if not output_subdir or not output_subdir.replace("-", "").replace("_", "").isalnum():
        raise ValueError("Use a plain directory name within outputs/yince")
    config = _load(Path(config_path))
    fingerprint = sha256(json.dumps(config, sort_keys=True).encode()).hexdigest()
    if not corrected_only and fingerprint != ARCHIVE_CONFIG:
        raise ValueError("This paired forensic study requires the frozen composite_cn_a.json")
    if corrected_only and output_subdir == "legacy":
        raise ValueError("Use a separate subdirectory for a corrected-only run")
    code = _code()
    frames, bounds = _source(config)
    dest = OUTPUT / output_subdir
    if dest.resolve().parent != OUTPUT.resolve() or dest.is_symlink():
        raise ValueError("Output must remain inside the YINCE directory")
    dest.mkdir(exist_ok=True, parents=True)
    with TemporaryDirectory(dir=dest) as staging:
        tmp = Path(staging)
        result = {"archived_attribution": "not_checked"} if corrected_only else _forensics(config, frames, tmp)
        result.update(_correct(config, frames, bounds, tmp))
        result["config_sha256"] = fingerprint
        if _code() != code:
            raise RuntimeError("Research code changed during replay")
        result["code_sha256"] = code
        result["packages"] = {p: version(p) for p in ("pandas", "numpy", "scikit-learn", "pyarrow")}
        _write(tmp / "config.json", config)
        result["output_sha256"] = {file.name: digest(file) for file in sorted(tmp.iterdir())}
        _write(tmp / "summary.json", result)
        for name in [*result["output_sha256"], "summary.json"]:
            (tmp / name).replace(dest / name)
    return result


def main():
    parser = argparse.ArgumentParser(description="Reproduce the CN_A archive and run the paired correction")
    parser.add_argument("--config", type=Path, default=CONFIG)
    parser.add_argument("--output-subdir", help="Directory under model-test/outputs/yince")
    parser.add_argument("--corrected-only", action="store_true",
                        help="Run from a source-lock snapshot without the historical result archive")
    args = parser.parse_args()
    name = args.output_subdir or ("paired_cn_a" if args.corrected_only else "legacy")
    print(json.dumps(run(args.config, output_subdir=name, corrected_only=args.corrected_only), indent=2))


if __name__ == "__main__":
    main()
