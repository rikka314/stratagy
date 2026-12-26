"""Locked, paired, calendar walk-forward research. All rates in decimals."""
from __future__ import annotations
import json
import re
from hashlib import sha256
from pathlib import Path
from datetime import datetime, timezone
from importlib.metadata import version
import numpy as np
import pandas as pd
from .data import OUTPUT, ROOT, RATES, demo, snapshots, digest, bars
from .models import features, positions, fit

PROTOCOL = dict(version=1, horizon=5, purge=20, validation=63, tuning_trials=0,
                seed=42, periods=252, bootstrap=1000, block=20, max_abs_jump=.5,
                rates=RATES, risk=[0, 1], test_sessions=126, min_history=400)


def key(obj):
    return sha256(json.dumps(obj, sort_keys=True, allow_nan=False).encode()).hexdigest()


def code_lock():
    paths = ["yince/"+s+".py" for s in ("data","benchmark","models")]
    paths += ["core/"+s+".py" for s in ("signals", "fa_filter", "indicators")]
    return {p:digest(ROOT/p) for p in paths}


def diagnostics(f):
    bad = (f.high < f[["open","close","low"]].max(axis=1)) | (f.low > f[["open","close"]].min(axis=1))
    return dict(inconsistent_ohlc=int(bad.sum()), zero_volume=int((f.volume == 0).sum()),
                jumps=int((f[["open","close"]].pct_change().abs() > PROTOCOL["max_abs_jump"]).any(axis=1).sum()))


def trade(prices, signals, days, cost):
    """Positions decided at prior observed close. Only trade at observed opens.

    Each test starts in cash and liquidates at its terminal open. Missing opens
    hold the previous position and mark. The next observed price realizes the gap.
    """
    signals = signals.astype("float64")
    if (not signals.index.equals(prices.index) or not np.isfinite(signals).all().all()
            or ((signals < 0) | (signals > 1)).any().any()):
        raise ValueError("invalid strategy output")
    op = prices.open.reindex(days)
    if pd.isna(op.iloc[-1]):
        raise ValueError("terminal liquidation price unavailable")
    previous = signals.shift(1).reindex(days)
    target = previous.where(op.notna(), axis=0).ffill().fillna(0)
    target.iloc[-1] = 0.
    if not np.isfinite(target).all().all() or ((target < 0)|(target > 1)).any().any():
        raise ValueError("invalid exposure")
    turnover = target.diff().abs()
    turnover.iloc[0] = target.iloc[0]
    opening = op.ffill()
    change = opening.pct_change(fill_method=None).fillna(0)
    gross = target.shift(1).fillna(0).mul(change, axis=0)
    # Combine first entry with the first interval, not a fictitious extra day.
    gross = gross.iloc[1:].copy()
    fees = turnover.iloc[1:].copy()
    fees.iloc[0] += turnover.iloc[0]
    pos = target.iloc[:-1].copy()
    pos.index = gross.index
    net = gross - fees * cost
    return pos, fees, net, change.iloc[1:]


def evaluate(net, pos, turnover, cost):
    daily = np.array(net, float)
    nav = (1 + daily).cumprod()
    dd = nav / np.maximum.accumulate(np.r_[1., nav])[1:] - 1
    sd = daily.std(ddof=1)
    return dict(total=float(nav[-1]-1), sharpe=float(np.sqrt(252)*daily.mean()/sd) if sd>1e-12 else None,
                drawdown=float(dd.min()), exposure=float(np.mean(pos)), turnover=float(np.sum(turnover)),
                cost=float(cost*np.sum(turnover)), cost2x_total=float(np.prod(1+daily-cost*turnover)-1),
                cost4x_total=float(np.prod(1+daily-3*cost*turnover)-1))


def inference(net):
    """Circular time blocks keep all stocks and strategies from one date together."""
    n = len(net)
    b = PROTOCOL["block"]
    indices = np.random.default_rng(42).integers(n, size=(1000, (n+b-1)//b))
    idx = ((indices[:,:,None]+np.arange(b))%n).reshape(1000, -1)[:,:n]
    diff = net.sub(net["Half"], axis=0).to_numpy()
    sims = diff[idx].mean(axis=1)*252
    return {name:dict(delta_half=float(diff[:,i].mean()*252),
                      ci=np.quantile(sims[:,i],[.025,.975]).tolist())
            for i,name in enumerate(net)}


def run_market(frames, market, *, full=False, custom=None, hashes=None):
    cost = RATES[market]
    dates = pd.DatetimeIndex(sorted(set().union(*(df.index for df in frames.values()))))
    if full:
        dates = dates[dates <= min(df.index.max() for df in frames.values())]
    width, count = (126,4) if full else (63,3)
    if len(dates) < width*count + 300:
        raise ValueError("insufficient history")
    qa = {s:diagnostics(f) for s,f in frames.items()}
    excluded, folds, daily, metrics, proofs = [], [], [], [], []
    for symbol,f in frames.items():
        if len(f)<200:
            excluded.extend(dict(symbol=symbol, fold=i+1, reason=["short_history"]) for i in range(count))
    if custom is not None:
        from .sdk import check_custom
        proofs = [check_custom(s, custom, f) for s,f in frames.items()]
    featured = {s:features(f) if full else f for s,f in frames.items() if len(f) >= 200}
    for i in range(count):
        j = len(dates)-1-width*(count-i)
        days = dates[j:j+width+1]
        validation, cutoff = dates[j-63], dates[j-83]
        usable = {}
        for s, f in featured.items():
            reasons = []
            if (f.index < cutoff).sum() < (400 if full else 150):
                reasons.append("short_training")
            if any(diagnostics(frames[s].loc[lambda a:a.index<days[0]]).values()):
                reasons.append("quality_flag")
            if days[-1] not in f.index or len(f.index.intersection(days)) < width*.8:
                if not reasons:
                    raise ValueError(f"incomplete test for eligible {s} in {i+1}")
            if reasons:
                excluded.append(dict(symbol=s, fold=i+1, reason=reasons))
            else:
                usable[s] = f.loc[:days[-1]]
        if not usable:
            raise ValueError(f"no eligible symbols {market} fold {i+1}")
        # Fit membership is based ONLY on information available before validation.
        trainable = {s:f for s,f in featured.items() if (f.index < cutoff).sum() >= 400
                     and not any(diagnostics(frames[s].loc[lambda a:a.index<cutoff]).values())}
        predict, training = fit(trainable, cutoff) if full else (None, {})
        fold = dict(fold=i+1, start=str(days[0].date()), end=str(days[-1].date()),
                    validation=str(validation.date()), symbols=len(usable), **training)
        folds.append(fold)
        print(market, fold, flush=True)
        for symbol,f in usable.items():
            signals = positions(f, predict, cost, validation)
            if custom is not None:
                from .sdk import custom_output
                signals["Custom"] = custom_output(custom, frames[symbol].loc[:days[-1]])
            # Independent truncation audit of every decision model at the fold midpoint.
            end = days[width//2]
            trunc = frames[symbol].loc[:end]
            sub = positions(features(trunc) if full else trunc, predict, cost, validation)
            if custom is not None:
                sub["Custom"] = custom_output(custom,trunc)
            left = sub.loc[days[0]:end]
            if not np.isfinite(left).all().all() or left.empty:
                raise ValueError("invalid prefix")
            err = float((signals.loc[left.index]-left).abs().max().max())
            if err > 1e-6 or not np.isfinite(err):
                raise ValueError(f"prefix changed {symbol} {err}")
            pos, turn, net, move = trade(f, signals, days, cost)
            # Independently find each executable opening and the prior observed close.
            rows = f.index.get_indexer(days[:-1])
            idx = np.maximum.accumulate(rows)
            expected_pos = np.zeros_like(pos.values)
            expected_pos[idx>0] = signals.values[idx[idx>0]-1]
            if not np.allclose(expected_pos,pos,atol=1e-10,rtol=0):
                raise ValueError("historical execution timing mismatch")
            delta = np.abs(np.diff(np.vstack([np.zeros(len(pos.columns)), pos, np.zeros(len(pos.columns))]), axis=0))
            expected = delta[1:].copy()
            expected[0] += delta[0]
            if not np.allclose(expected, turn, atol=1e-10, rtol=0) or not np.allclose(
                pos.to_numpy()*np.asarray(move)[:,None] - cost*expected, net, atol=1e-10,rtol=0):
                raise ValueError("independent execution check failed")
            proofs.append(dict(symbol=symbol,fold=i+1,prefix_rows=len(left),max_error=err))
            for name in pos:
                metrics.append(dict(symbol=symbol,fold=i+1,model=name,
                                    **evaluate(net[name],pos[name],turn[name].values,cost)))
            table = pd.concat(dict(net=net, position=pos, turnover=turn), axis=1)
            table.columns = [field+"|"+name for field,name in table.columns]
            daily.append(table.assign(symbol=symbol,fold=i+1,move=move).rename_axis("date").reset_index())
    panel = pd.concat(daily, ignore_index=True)
    if panel.duplicated(["date","symbol"]).any() or panel.isna().any().any():
        raise ValueError("unpaired or invalid returns")
    means = panel.groupby("date").mean(numeric_only=True)
    def get(field):
        return means.filter(like=field+"|").rename(columns=lambda s:s.split("|")[1])
    net, pos, turn = map(get, ["net","position","turnover"])
    ci = inference(net)
    result = []
    for name in net:
        row = evaluate(net[name],pos[name],turn[name].values,cost)
        per_fold = [float(np.prod(1+net[name].iloc[i*width:(i+1)*width])-1) for i in range(count)]
        dispersion = [m["total"] for m in metrics if m["model"]==name]
        result.append(dict(model=name,**row,**ci[name],fold_returns=per_fold,
                           excess_buy_hold=row["total"]-float((1+net["Buy & Hold"]).prod()-1),
                           positive_fraction=float(np.mean(np.array(dispersion)>0)),
                           constant_groups=int(sum(not x for x in panel.groupby(["fold","symbol"])["position|"+name].nunique().gt(1)))))
    curves = (1+net).cumprod()
    summary = dict(market=market, cost_rate=cost, universe=len(frames),included=int(panel.symbol.nunique()),
                   sessions=len(net), symbol_days=len(panel), folds=folds, excluded=excluded,
                   metrics=result, dates=[str(t.date()) for t in net.index],
                   curves=curves.round(7).to_dict(orient="list"),
                   source_hashes=hashes or {s:sha256(f.to_csv().encode()).hexdigest() for s,f in frames.items()},
                   quality=qa, checks=proofs)
    return summary, panel, pd.DataFrame(metrics)



def execute(preset="quick", output=OUTPUT, source=None):
    from .report import report
    if preset not in ("quick","full"):
        raise ValueError(preset)
    full = preset == "full"
    out = Path(output)/preset
    out.mkdir(exist_ok=True, parents=True)
    code = code_lock()
    env = {p:version(p) for p in ["pandas","numpy","scikit-learn"]+(["torch","lightgbm"] if full else [])}
    protocol = dict(PROTOCOL, preset=preset, test_sessions=126 if full else 63,
                    min_history=400 if full else 150, folds=4 if full else 3)
    summary = dict(protocol=protocol,source="frozen" if full else "synthetic",code=code,
                   packages=env, markets=[])
    stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%S%fZ")
    run_dir = out/stamp
    run_dir.mkdir()
    for market in (["US","CN_A"] if full else ["US"]):
        data, hashes = snapshots(market,source) if full else (demo(),None)
        market_result,daily,metrics = run_market(data,market,full=full,hashes=hashes)
        summary["markets"].append(market_result)
        daily.to_csv(run_dir/f"{market}-daily.csv.gz",index=False,compression="gzip",float_format="%.12g")
        metrics.to_csv(run_dir/f"{market}-metrics.csv",index=False)
    if code_lock() != code:
        raise RuntimeError("code changed during run")
    summary["fingerprint"] = key(summary)
    summary["run"] = stamp
    summary["artifacts"] = {p.name:digest(p) for p in run_dir.iterdir()}
    (run_dir/"report.html").write_text(report(summary),encoding="utf8")
    raw = json.dumps(summary,indent=2,allow_nan=False)
    (run_dir/"summary.json").write_text(raw,encoding="utf8")
    tmp = out/(stamp+".tmp")
    tmp.write_text(raw,encoding="utf8")
    tmp.replace(out/"summary.json")
    print(run_dir/"report.html",summary["fingerprint"],flush=True)
    return summary


def verify(path, source=None):
    path = Path(path)
    obj = json.loads(path.read_text(encoding="utf8"))
    if not re.fullmatch(r"\d{8}T\d{12}Z",obj["run"]):
        raise ValueError("invalid run ID")
    names = ["US", "CN_A"] if obj["source"] == "frozen" else ["US"]
    expected = {market+suffix for market in names for suffix in ("-daily.csv.gz","-metrics.csv")}
    if set(obj.get("artifacts",{}))!=expected or [m["market"] for m in obj["markets"]]!=names:
        raise ValueError("incomplete inventory")
    folder = path.parent if path.parent.name==obj["run"] else path.parent/obj["run"]
    if obj["code"] != code_lock() or obj["packages"] != {k:version(k) for k in obj["packages"]}:
        raise ValueError("code or runtime changed")
    for market in obj["markets"]:
        if obj["source"]=="frozen" and market["source_hashes"] != snapshots(market["market"],source)[1]:
            raise ValueError("input mismatch")
    for name, digest_value in obj["artifacts"].items():
        if digest(folder/name)!=digest_value:
            raise ValueError(f"artifact changed {name}")
    if key({k:v for k,v in obj.items() if k not in ("fingerprint","run","artifacts")})!=obj["fingerprint"]:
        raise ValueError("summary changed")
    from .report import report
    if (folder/"report.html").read_text(encoding="utf8") != report(obj):
        raise ValueError("report changed")
    if json.loads((folder/"summary.json").read_text(encoding="utf8"))!=obj:
        raise ValueError("snapshot index mismatch")
    print("verified", obj["fingerprint"])

