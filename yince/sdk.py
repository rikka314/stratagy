"""Offline research API. No credentials, downloaded data, or order endpoints."""
from dataclasses import dataclass
from pathlib import Path
from hashlib import sha256
import numpy as np
import pandas as pd
from .data import RATES, bars, demo
from .audit import prefix_check, behavior_check, feature_check
from .report import report


def custom_output(fn, frame):
    result = fn(frame.copy(deep=True))
    if isinstance(result,pd.Series) and not result.index.equals(frame.index):
        raise ValueError("decision index differs from prices")
    values = np.asarray(result,dtype=float)
    if values.shape != (len(frame),) or not np.isfinite(values).all() or np.any((values<0)|(values>1)):
        raise ValueError("return one finite exposure in [0,1] per observation")
    return values


def check_custom(symbol, fn, frame):
    def predict(f):
        return custom_output(fn, f)
    proof = prefix_check(predict, frame)
    if proof["changed"]:
        raise ValueError(f"{symbol}: strategy changed a past decision {proof}")
    if not np.array_equal(predict(frame),predict(frame)):
        raise ValueError("non-reproducible decisions")
    return dict(symbol=symbol,**proof,issues=behavior_check(predict(frame)),
                feature_response=feature_check(predict,frame,frame.columns))


@dataclass
class Result:
    summary: dict
    daily: pd.DataFrame
    metrics: pd.DataFrame

    def compare_baselines(self):
        return pd.DataFrame(self.summary["markets"][0]["metrics"]).set_index("model")

    def export_report(self,path):
        Path(path).write_text(report(self.summary),encoding="utf8")
        return Path(path)


@dataclass
class Experiment:
    market: str = "US"
    strategy: object = None
    benchmark: str = "buy_and_hold"
    validation: str = "walk_forward"
    data: object = None

    def run(self):
        from .benchmark import run_market,key
        if (self.market not in RATES or self.benchmark!="buy_and_hold" or self.validation!="walk_forward"):
            raise ValueError("requires US or CN_A, buy_and_hold and walk_forward")
        data = self.data
        if isinstance(data,pd.DataFrame):
            data = {"custom":data}
        frames = demo() if data is None else {s:bars(f) for s,f in data.items()}
        m,daily,metrics = run_market(frames,self.market,custom=self.strategy)
        obj = dict(markets=[m],source="synthetic" if data is None else "supplied")
        obj["tables"] = {k:sha256(a.to_csv().encode()).hexdigest()
                         for k,a in (("daily",daily),("metrics",metrics))}
        obj["fingerprint"] = key(obj)
        return Result(obj,daily,metrics)


@dataclass
class AuditReport:
    failures: list
    warnings: list

    @property
    def passed(self):
        return not self.failures

    def show_failures(self):
        for message in self.failures:
            print(message)
        return self.failures


class AuditSuite:
    def evaluate(self,result):
        from .benchmark import key
        m = result.summary["markets"][0]
        errors, warnings = [], []
        for name,table in (("daily",result.daily),("metrics",result.metrics)):
            if sha256(table.to_csv().encode()).hexdigest()!=result.summary.get("tables",{}).get(name):
                errors.append(name+": table changed")
        if key({k:v for k,v in result.summary.items() if k!="fingerprint"}) != result.summary["fingerprint"]:
            errors.append("summary modified")
        for check in m["checks"]:
            errors.extend(f"{check['symbol']}: {e}" for e in check.get("issues",[]))
        if m["excluded"]:
            errors.append("coverage exclusions")
        d = result.daily
        if len(d)!=m["symbol_days"] or d.duplicated(["symbol","date"]).any() or d.isna().any().any():
            errors.append("panel coverage")
        for row in m["metrics"]:
            name = row["model"]
            if row["constant_groups"] and name not in {"Buy & Hold","Half"}:
                target = errors if row["constant_groups"]==sum(f["symbols"] for f in m["folds"]) else warnings
                target.append(f"{name}: constant exposure in {row['constant_groups']} windows")
            cols = ["position|"+name,"turnover|"+name,"net|"+name]
            if not set(cols).issubset(d):
                errors.append(name+": missing series")
                continue
            for _, g in d.groupby(["symbol","fold"]):
                pos,turn,net = (g[k].to_numpy() for k in cols)
                change = abs(np.diff(np.r_[0,pos,0]))
                change[1] += change[0]
                if not np.allclose(turn,change[1:],rtol=0,atol=1e-10) or not np.allclose(
                        pos*g.move - m["cost_rate"]*turn, net, rtol=0,atol=1e-10):
                    errors.append(name+": execution")
                    break
            curve = (1+d.groupby("date")[cols[2]].mean()).cumprod()
            if len(curve)!=len(m["dates"]) or not np.allclose(curve,m["curves"][name],rtol=0,atol=1e-7):
                errors.append(name+": equity")
        return AuditReport(errors,warnings)

