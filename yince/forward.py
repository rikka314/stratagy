"""Append-only local paper ledger. Historical replay never calls the live writer."""
from __future__ import annotations

import argparse
import contextlib
import json
import os
import sqlite3
import sys
import tempfile
from datetime import datetime, timezone
from pathlib import Path
from zoneinfo import ZoneInfo

from .forward_data import (
    BPS, HOME, LIVE, MARKETS, MODELS, archive, bars, encoded, fetch, freeze, load, sha, targets,
)
from .forward_sim import mark, replay, stats, version


def utc():
    return datetime.now(timezone.utc)


def code_lock():
    return {**version(), "forward.py": sha(Path(__file__).read_bytes())}


def profile():
    params = {}
    for market, symbols in LIVE.items():
        arch = archive(market)
        for symbol in symbols:
            params[f"{market}-{symbol}"] = {m: arch["params"][symbol, m] for m in MODELS}
    return {"version": 1, "params": params, "cost_bps": BPS, "bars": 300,
            "code": code_lock(),
            "protocol": "paper-only, same-session close signal, next observed open fill, no stop orders"}


@contextlib.contextmanager
def ledger(folder, *, create=False):
    folder.mkdir(parents=True, exist_ok=True)
    db = folder / "paper.sqlite"
    if not create and not db.exists():
        raise FileNotFoundError("no initialized paper ledger")
    with contextlib.closing(sqlite3.connect(db, timeout=20)) as conn:
        if create:
            conn.executescript("""
                CREATE TABLE IF NOT EXISTS events(
                    id INTEGER PRIMARY KEY, kind TEXT, event_key TEXT UNIQUE NOT NULL,
                    content BLOB NOT NULL, parent TEXT NOT NULL, digest TEXT UNIQUE NOT NULL);
                CREATE TRIGGER IF NOT EXISTS immutable_update BEFORE UPDATE ON events
                    BEGIN SELECT RAISE(ABORT, 'append only'); END;
                CREATE TRIGGER IF NOT EXISTS immutable_delete BEFORE DELETE ON events
                    BEGIN SELECT RAISE(ABORT, 'append only'); END;
            """)
        with conn:
            conn.execute("BEGIN IMMEDIATE")
            yield conn


def append(db, kind, key, event):
    last = db.execute("SELECT digest FROM events ORDER BY id DESC LIMIT 1").fetchone()
    parent = last[0] if last else ""
    digest = sha(encoded([kind, key, parent, event]))
    db.execute("INSERT INTO events(kind,event_key,content,parent,digest) VALUES(?,?,?,?,?)",
               (kind, key, encoded(event), parent, digest))
    return digest


def events(db, folder):
    """Check every link and input snapshot, including the freeze record."""
    previous = ""
    rows = []
    for kind, key, content, parent, digest in db.execute(
            "SELECT kind,event_key,content,parent,digest FROM events ORDER BY id"):
        obj = json.loads(content)
        if previous != parent or sha(encoded([kind, key, parent, obj])) != digest:
            raise ValueError("ledger verification failed")
        if obj.get("feed"):
            path = folder / "inputs" / (obj["feed"] + ".json")
            if sha(path.read_bytes()) != obj["feed"]:
                raise ValueError("paper input digest mismatch")
        previous = digest
        rows.append((kind, obj))
    if rows and rows[0][0] != "freeze":
        raise ValueError("missing freeze")
    return rows


def inspect_stream(db, market, symbol):
    data = db.execute("SELECT content FROM events WHERE kind = 'session' AND event_key LIKE ? ORDER BY id",
                      (f"{market}:{symbol}:%",))
    return [json.loads(row[0]) for row in data]


def record(db, folder, spec, feed, now):
    """Record only a fresh completed local close. Never infer an unobserved past signal."""
    market, symbol = feed["market"], feed["symbol"]
    zone = ZoneInfo(MARKETS[market])
    local = now.astimezone(zone)
    observed = datetime.fromisoformat(feed["observed_at"])
    if not 0 <= (now - observed).total_seconds() < 900:
        raise ValueError("stale input timestamp")
    df = bars(feed, observed)
    day = df.date.iat[-1].date()
    if (local.date() - day).days > 5:
        raise ValueError("stale prices")
    if (local.weekday() >= 5 or day != local.date()
            or local.hour < (17 if market == "US" else 16)):
        return "waiting"
    prior = inspect_stream(db, market, symbol)
    if prior and prior[-1]["as_of"] == day.isoformat():
        return "duplicate"
    last = prior[-1] if prior else None
    if last and last["as_of"] >= day.isoformat():
        raise ValueError("backdated observation rejected")
    if last:
        idx = list(df.date.dt.strftime("%Y-%m-%d"))
        if last["as_of"] not in idx:
            raise ValueError("prior observation absent, cannot settle paper positions")
        start = idx.index(last["as_of"]) + 1
    else:
        start = len(df)
    pending = {}
    changes = df.close.pct_change().iloc[1:]
    ratio = float(changes.tail(20).std() / max(1e-9, changes.iloc[-140:-20].std()))
    for model, params in spec["params"][f"{market}-{symbol}"].items():
        weights = targets(df, model, params)
        target = float(weights.iat[-1])
        if not 0 <= target <= 1:
            raise ValueError("invalid signal")
        history = []
        holding = last["models"][model]["position"] if last else 0.
        for i in range(start, len(df)):
            # After an outage only the already-recorded signal can fill.
            trade = last["models"][model]["target"] if i == start else None
            op = float(df.open.iat[i])
            close = float(df.close.iat[i])
            action = mark(holding, trade, float(df.close.iat[i-1]), op, close, BPS[market])
            holding = action["position"]
            history.append({"date": str(df.date.iat[i].date()), "open": op, "close": close,
                            "target": trade, **action})
        pending[model] = {"target": target, "position": holding, "marks": history}
    digest = sha(encoded(feed))
    freeze(folder / "inputs" / f"{digest}.json", feed)
    append(db, "session", f"{market}:{symbol}:{day}",
           {"market": market, "symbol": symbol, "as_of": day.isoformat(), "models": pending,
            "recorded_at": now.isoformat(), "feed": digest, "model_id": sha(encoded(spec)),
            "vol_ratio": ratio, "missed_decisions": max(0, len(df) - start - 1)})
    return "recorded"


def live_summary(rows):
    spec = rows[0][1]["profile"]
    result = {"decisions": 0, "executions": 0, "rebalances": 0, "latest_date": None,
              "models": [], "watchlist": sum(len(v) for v in spec["params"].values()),
              "frozen_at": rows[0][1]["created_at"], "id": sha(encoded(spec))}
    groups = {}
    for kind, row in rows:
        if kind != "session":
            continue
        for m in row["models"]:
            groups.setdefault((row["market"], row["symbol"], m), []).append(row)
    for (market, symbol, model), observations in sorted(groups.items()):
        last = observations[-1]
        pos = last["models"][model]
        marks = [r for x in observations for r in x["models"][model]["marks"]]
        result["decisions"] += len(observations)
        result["executions"] += sum(r["target"] is not None for r in marks)
        result["rebalances"] += sum(r["turnover"] > 1e-10 for r in marks)
        result["latest_date"] = max(last["as_of"], result["latest_date"] or "")
        result["models"].append({
            "market": market, "symbol": symbol, "model": model, "as_of": last["as_of"],
            "recorded_at": last["recorded_at"], "target": pos["target"], "position": pos["position"],
            "drift": not 0.5 <= last["vol_ratio"] <= 2., "vol_ratio": last["vol_ratio"],
            "missed_decisions": sum(r["missed_decisions"] for r in observations),
            **(stats(marks) if marks else {"days": 0, "drawdown": None, "net_return": None})})
    return result


def update(folder, markets):
    """Freeze once before any observation. Keep failures isolated by instrument."""
    with ledger(folder, create=True) as db:
        rows = events(db, folder)
        if not rows:
            if (folder / "anchor.json").exists():
                raise ValueError("existing freeze anchor but missing ledger")
            spec = profile()
            append(db, "freeze", "freeze", {"created_at": utc().isoformat(), "profile": spec})
        else:
            spec = rows[0][1]["profile"]
        if spec["code"] != code_lock():
            raise ValueError("frozen code changed; review before creating a new run")
        if spec["cost_bps"] != BPS:
            raise ValueError("frozen costs changed")
    freeze(folder / "anchor.json", {"profile_sha256": sha(encoded(spec))})
    report = {}
    for market in markets:
        local = utc().astimezone(ZoneInfo(MARKETS[market]))
        if local.weekday() >= 5 or local.hour < (17 if market == "US" else 16):
            continue
        for symbol in LIVE[market]:
            try:
                feed = fetch(market, symbol, spec["bars"])
                if (feed["market"], feed["symbol"]) != (market, symbol):
                    raise ValueError("wrong symbol")
                with ledger(folder) as db:
                    outcome = record(db, folder, spec, feed, utc())
                report[f"{market}-{symbol}"] = {
                    "state": outcome, "last_quote": feed["rows"][-1][0]}
            except (ValueError, KeyError, OSError, IndexError, TypeError) as exc:
                error = str(exc)[:140] if isinstance(exc, ValueError) else type(exc).__name__
                report[f"{market}-{symbol}"] = {"state": "error", "error": error}
    with ledger(folder) as db:
        stamp = utc().isoformat()
        append(db, "health", stamp, {"checked_at": stamp, "instruments": report})
    return report


def _atomic(path, obj):
    path.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile(dir=path.parent, delete=False) as fp:
        fp.write(encoded(obj))
        fp.flush()
        os.fsync(fp.fileno())
    os.replace(fp.name, path)


def publish(home):
    live_dir = home / "paper"
    replay_dir = home / "replay" / "august-2026"
    latest = replay_dir / "latest.json"
    simulated = {"status": "unavailable", "models": [], "aggregate": [], "excluded": []}
    if latest.exists():
        replay_id = load(latest)["id"]
        path = replay_dir / "evidence" / (replay_id + ".json")
        data = path.read_bytes()
        if sha(data) != replay_id:
            raise ValueError("replay evidence mismatch")
        bundle = json.loads(data)
        for instrument, body in bundle["evidence"].items():
            if sha((replay_dir / "feeds" / (instrument + ".json")).read_bytes()) != body["feed_sha256"]:
                raise ValueError("replay feed mismatch")
        simulated = {**bundle["summary"], "id": replay_id}
    live = {"decisions": 0, "executions": 0, "latest_date": None, "models": [], "watchlist": 0}
    health, last_update = {}, None
    if (live_dir / "anchor.json").exists() or (live_dir / "paper.sqlite").exists():
        with ledger(live_dir) as db:
            rows = events(db, live_dir)
            if not rows:
                raise ValueError("missing paper records")
            live = live_summary(rows)
            if load(live_dir / "anchor.json")["profile_sha256"] != live["id"]:
                raise ValueError("freeze anchor mismatch")
            for kind, row in rows:
                if kind == "health":
                    last_update = row["checked_at"]
                    for symbol, report in row["instruments"].items():
                        health[symbol] = {"checked_at": row["checked_at"], **report}
    alerts = [f"{k}: {v['error']}" for k, v in health.items() if v["state"] == "error"]
    if live.get("id") and rows[0][1]["profile"]["code"] != code_lock():
        alerts.append("frozen code changed; update disabled")
    for r in live["models"]:
        if r["drift"]:
            alerts.append(f"{r['market']} {r['symbol']}: volatility ratio {r['vol_ratio']:.2f}")
        if r["missed_decisions"]:
            alerts.append(f"{r['market']} {r['symbol']}: missed {r['missed_decisions']} decisions")
    status = "ready" if live["decisions"] else "waiting"
    summary = {"schema": 1, "mode": "paper", "generated_at": utc().isoformat(),
               "status": "partial" if alerts else status, "live": live, "health": health,
               "last_update": last_update,
               "alerts": list(dict.fromkeys(alerts)), "replay": simulated}
    _atomic(home / "summary.json", summary)
    return summary


def demo():
    from .data import demo as dataset
    from .forward_sim import simulate
    df = next(iter(dataset().values())).reset_index()
    positions = targets(df, "mean", {}).to_numpy()
    history = simulate(df, positions, 300, BPS["US"])
    return {"mode": "synthetic_offline", **stats(history), "sample": history[0]}


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", choices=["update", "replay", "status", "verify", "demo"])
    parser.add_argument("--market", choices=list(MARKETS))
    parser.add_argument("--offline", action="store_true", help="replay from existing snapshots")
    args = parser.parse_args(argv)
    if args.action == "demo":
        print(json.dumps(demo()))
        return 0
    if args.offline and args.action != "replay":
        parser.error("--offline is only valid with replay")
    if args.market and args.action != "update":
        parser.error("--market is only valid with update")
    rc = 0
    try:
        if args.action == "update":
            report = update(HOME / "paper", [args.market] if args.market else MARKETS)
            print(json.dumps(report))
            rc = int(any(r["state"] == "error" for r in report.values()))
        elif args.action == "replay":
            folder = HOME / "replay" / "august-2026"
            out = replay(folder, offline=args.offline)
            if not out["models"]:
                raise ValueError("no eligible models; replay evidence unavailable")
            _atomic(folder / "latest.json", {"id": out["id"]})
            print(json.dumps(out["aggregate"]))
        elif args.action == "verify" and not (HOME / "paper" / "anchor.json").exists():
            raise ValueError("no paper freeze to verify")
        summary = publish(HOME)
        if args.action == "verify" and "frozen code changed; update disabled" in summary["alerts"]:
            return 1
        print(json.dumps({"status": summary["status"], "decisions": summary["live"]["decisions"],
                          "executions": summary["live"]["executions"], "alerts": summary["alerts"],
                          "replay": len(summary["replay"]["models"]), "report": str(HOME / "summary.json")}))
        return rc
    except (ValueError, KeyError, OSError, sqlite3.DatabaseError) as exc:
        print(f"forward stopped: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
