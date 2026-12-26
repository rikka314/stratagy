"""Per-market pooled models. All learnable transforms fit only the current training slice."""
import numpy as np
import pandas as pd
from core.fa_filter import FA_SOURCE_COLUMNS, fit_fa
from core.indicators import add_indicators
from core.signals import compute_signals

FEATURES = list(FA_SOURCE_COLUMNS)
PARAMS = dict(rsi_lower=30, rsi_upper=70, adx_threshold=20, momentum_short=5,
              momentum_long=20, score_lookback=60, score_mid_pct=.6, score_high_pct=.85,
              weight_mom_short=1., weight_mom_long=1., weight_macd=1., weight_rsi=1.,
              weight_vol=1., entry_threshold=.2, exit_threshold=-.2)
SEQ = 10


def features(bars):
    indicators = add_indicators(bars.reset_index(), 14, 12, 26, 9, 12, 26, 14, 14)
    return compute_signals(indicators, **PARAMS).set_index("date")


def sequence(x):
    padded = np.pad(x, ((SEQ - 1, 0), (0, 0)), mode="edge")
    return np.lib.stride_tricks.sliding_window_view(padded, SEQ, axis=0).swapaxes(1, 2)


def fit(frames, cutoff):
    from sklearn.preprocessing import StandardScaler
    from sklearn.linear_model import Ridge, ElasticNet
    from lightgbm import LGBMRegressor
    import torch
    from torch import nn

    train = []
    for frame in frames.values():
        f = frame.loc[frame.index < cutoff].copy()
        # Labels constructed only AFTER the time cut. Last six observations excluded.
        f["label"] = f.open.shift(-6) / f.open.shift(-1) - 1
        train.append(f.iloc[120:-6].dropna(subset=["label"]))
    data = pd.concat(train)
    scale = StandardScaler().fit(data[FEATURES].fillna(0))

    def transform(f):
        return scale.transform(f[FEATURES].fillna(0)).clip(-6, 6)

    x = transform(data)
    y = data.label.to_numpy().clip(-.5, .5)
    models = {
        "Ridge": Ridge(alpha=10.),
        "ElasticNet": ElasticNet(alpha=.0002, l1_ratio=.2, max_iter=2000),
        "LightGBM": LGBMRegressor(n_estimators=50, num_leaves=12, max_depth=5, n_jobs=1,
                                   random_state=42, deterministic=True, force_col_wise=True, verbosity=-1),
    }
    for estimator in models.values():
        estimator.fit(x, y)
    torch.set_num_threads(2)
    torch.manual_seed(42)
    # Build sequences independently for every stock. No cross-symbol state.
    sx = torch.tensor(np.concatenate([sequence(transform(f)) for f in train if len(f)]), dtype=torch.float32)
    sy = torch.tensor(y * 10, dtype=torch.float32)
    cell = nn.LSTM(len(FEATURES), 12, batch_first=True)
    head = nn.Linear(12, 1)
    optimizer = torch.optim.Adam([*cell.parameters(), *head.parameters()], lr=.003)
    for _ in range(3):
        for batch in torch.randperm(len(x)).split(512):
            pred = head(cell(sx[batch])[0][:, -1]).flatten()
            loss = nn.functional.smooth_l1_loss(pred, sy[batch])
            optimizer.zero_grad()
            loss.backward()
            optimizer.step()
    fa = fit_fa(data, 3, tol=len(data)*1e-4)
    if fa.fa.n_iter_ >= fa.fa.max_iter:
        raise RuntimeError('FactorAnalysis failed to converge')

    @torch.no_grad()
    def predict(f):
        x = transform(f)
        predictions = {name: (model.booster_.predict(x, num_threads=1) if name == "LightGBM"
                              else model.predict(x)) for name, model in models.items()}
        tensor = torch.tensor(sequence(x), dtype=torch.float32)
        predictions["LSTM"] = head(cell(tensor)[0][:, -1]).flatten().numpy() / 10
        out = {k: .5 + .5 * np.tanh(v / .02) for k,v in predictions.items()}
        # Include the same indicator warm-up as the regular SM path.
        out["SM"] = f.target_position.to_numpy()
        out["FSM"] = compute_signals(f.reset_index(), fsm_mode=True, fa_model=fa,
                                     **PARAMS).target_position.to_numpy()
        return out

    return predict, dict(samples=len(x), max_training_date=str(data.index.max().date()),
                         label_cutoff_exclusive=str(pd.Timestamp(cutoff).date()))


def controls(frame):
    ret = frame.close.pct_change()
    return pd.DataFrame({
        "Buy & Hold": 1., "Half": .5,
        "Vol target": (.12 / (ret.rolling(20).std() * np.sqrt(252))).clip(0, 1).fillna(0),
        "Momentum": (frame.close.pct_change(20) > 0).astype(float),
        "Reversion": (frame.close.pct_change(5) < 0).astype(float)
    }, index=frame.index)


def positions(frame, fitted, cost, start):
    out = controls(frame)
    if fitted is not None:
        for k, value in fitted(frame).items():
            out[k] = value
        # Net feedback for expert decisions through t-2 is known at close t.
        experts = out[["Half", "Momentum", "Reversion", "Ridge", "SM", "FSM"]]
        lag = experts.shift(2)
        feedback = lag.mul(frame.open.pct_change(), axis=0) - cost * lag.diff().abs()
        history = feedback.where(feedback.index.to_series().ge(start), axis=0)
        weights = np.exp((history.rolling(40, min_periods=20).sum().fillna(0) * 8).clip(-10,10))
        out["Adaptive mix"] = (experts * weights).sum(axis=1) / weights.sum(axis=1)
    return out

