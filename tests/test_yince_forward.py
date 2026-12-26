"""Isolated clocks, feeds, and ledgers. No network, real freeze or broker."""
from datetime import datetime, timedelta, timezone
import sqlite3

import numpy as np
import pandas as pd
import pytest

from yince import forward
from yince.forward_data import bars, freeze, load, sha
from yince.forward_sim import mark, simulate, stats


def observation(date, hour=22, close=100):
    now = datetime.fromisoformat(date).replace(tzinfo=timezone.utc, hour=hour)
    days = pd.bdate_range(end=date, periods=160)
    rows = [[str(day.date()), 100., 100., 103., 97., 10.] for day in days]
    rows[-1][2] = close
    return now, {"observed_at": now.isoformat(), "market": "US", "symbol": "AAPL",
                 "code": "usAAPL.OQ", "rows": rows}


def spec():
    return {"params": {"US-AAPL": {"naive": {}, "mean": {}}},
            "cost_bps": forward.BPS, "bars": 160,
            "code": {**forward.version(), "forward.py": sha(forward.Path(forward.__file__).read_bytes())}}


def start(folder):
    with forward.ledger(folder, create=True) as db:
        forward.append(db, "freeze", "freeze", {"created_at": "2026-12-01", "profile": spec()})


def test_overnight_before_new_target_and_next_open_fee():
    bought = mark(0, 1, 50, 100, 110, 3)
    assert bought["position"] == 1.
    assert bought["net"] == pytest.approx(1.1 / 1.0003 - 1.)
    assert mark(1, 0, 100, 120, 90, 8)["net"] == pytest.approx(1.2 * .9992 - 1)
    assert mark(1, 1, 100, 120, 90, 8)["net"] == pytest.approx(-.1)
    assert mark(.5, None, 100, 120, 90, 8)["net"] == pytest.approx(-.05)
    assert mark(.5, None, 100, 120, 90, 8)["cost"] == 0
    assert mark(0, 0, 100, 120, 90, 8)["turnover"] == 0
    for invalid in [np.nan, -1., 1.1]:
        with pytest.raises(ValueError):
            mark(.5, invalid, 100, 100, 100, 0)


def test_no_lookahead_or_skipped_cost():
    df = pd.DataFrame({"date": pd.bdate_range("2026-12-01", periods=3),
                       "open": [100, 120, 100], "close": [100, 100, 125]})
    x = simulate(df, [1., 0., 1.], 1, 3)
    assert x[0]["date"] == "2026-12-02"
    assert x[0]["signal"] == "2026-12-01"
    assert x[1]["target"] == 0
    assert stats(x)["drawdown"] == pytest.approx(100 / 120 / 1.0003 * .9997 - 1)


def test_cannot_fabricate_weekend_signals_or_trade_same_day(tmp_path):
    folder = tmp_path / "paper"
    start(folder)
    now, feed = observation("2026-12-04")
    with forward.ledger(folder) as db:
        assert forward.record(db, folder, spec(), feed, now) == "recorded"
        assert forward.record(db, folder, spec(), feed, now) == "duplicate"
        weekend, feed2 = observation("2026-12-05")
        assert forward.record(db, folder, spec(), feed2, weekend) == "waiting"
        live = forward.live_summary(forward.events(db, folder))
        assert live["decisions"] == 2 and live["executions"] == 0
        assert all(m["net_return"] is None for m in live["models"])
        with pytest.raises(sqlite3.IntegrityError):
            db.execute("DELETE FROM events")
        with pytest.raises(sqlite3.IntegrityError):
            db.execute("UPDATE events SET content = 'oops'")
    with forward.ledger(folder) as db:
        next_day, feed3 = observation("2026-12-07", close=101)
        forward.record(db, folder, spec(), feed3, next_day)
        live = forward.live_summary(forward.events(db, folder))
    assert live["decisions"] == 4 and live["executions"] == 2
    assert live["rebalances"] == 1
    naive = next(r for r in live["models"] if r["model"] == "naive")
    assert naive["net_return"] == pytest.approx(1.01 / 1.0003 - 1)


def test_recovery_marks_only_observed_signals(tmp_path):
    start(tmp_path)
    with forward.ledger(tmp_path) as db:
        for d in ("2026-12-01", "2026-12-04"):
            now, feed = observation(d)
            forward.record(db, tmp_path, spec(), feed, now)
        history = forward.inspect_stream(db, "US", "AAPL")
        assert len(history) == 2
        assert history[-1]["missed_decisions"] == 2
        marks = history[-1]["models"]["naive"]["marks"]
        assert [r["target"] for r in marks] == [1., None, None]
        assert marks[0]["date"] == "2026-12-02"
        assert forward.live_summary(forward.events(db, tmp_path))["executions"] == 2


def test_tamper_detection_and_stale_source(tmp_path):
    start(tmp_path)
    now, feed = observation("2026-12-01")
    with forward.ledger(tmp_path) as db:
        with pytest.raises(ValueError, match="stale input"):
            forward.record(db, tmp_path, spec(), feed, now + timedelta(days=1))
        forward.record(db, tmp_path, spec(), feed, now)
    path = next((tmp_path / "inputs").glob("*.json"))
    path.write_bytes(b"{}")
    with forward.ledger(tmp_path) as db:
        with pytest.raises(ValueError, match="digest mismatch"):
            forward.events(db, tmp_path)
    with pytest.raises(ValueError, match="immutable"):
        freeze(path, feed)


def test_data_checks_on_market_and_calendar():
    now, feed = observation("2026-12-01", hour=17)
    assert bars(feed, now).date.iat[-1].day == 30
    with pytest.raises(ValueError, match="mismatch"):
        bars({**feed, "symbol": "NVDA"}, now)
    with pytest.raises(ValueError, match="future"):
        bars(feed, now - timedelta(days=1))
    with pytest.raises(ValueError, match="duplicate"):
        bars({**feed, "rows": feed["rows"] + [feed["rows"][-1]]}, now)
    feed["rows"][-2][4] = -1
    with pytest.raises(ValueError, match="OHLC"):
        bars(feed, now)


def test_full_update_fails_closed_and_retries_atomically(monkeypatch, tmp_path):
    now, feed = observation("2026-12-01")
    monkeypatch.setattr(forward, "HOME", tmp_path)
    monkeypatch.setattr(forward, "LIVE", {"US": ["AAPL"]})
    monkeypatch.setattr(forward, "profile", spec)
    monkeypatch.setattr(forward, "utc", lambda: now)
    monkeypatch.setattr(forward, "fetch", lambda *_: (_ for _ in ()).throw(ValueError("feed down")))
    assert forward.main(["update", "--market", "US"]) == 1
    status = load(tmp_path / "summary.json")
    assert status["status"] == "partial" and status["live"]["decisions"] == 0
    now += timedelta(seconds=1)
    monkeypatch.setattr(forward, "fetch", lambda *_: feed)
    assert forward.main(["update", "--market", "US"]) == 0
    assert forward.main(["verify"]) == 0
    status = load(tmp_path / "summary.json")
    # A completed feed clears its source error; flat synthetic data still flags drift.
    assert status["health"]["US-AAPL"]["state"] == "recorded"
    assert all("volatility ratio" in a for a in status["alerts"])
    assert status["live"]["models"][0]["drift"]
    assert status["live"]["decisions"] == 2 and status["live"]["executions"] == 0
    monkeypatch.setattr(forward, "version", lambda: {"unseen": True})
    assert forward.main(["update", "--market", "US"]) == 1


def test_demo_is_synthetic_and_disjoint(tmp_path, monkeypatch):
    monkeypatch.setattr(forward, "HOME", tmp_path)
    assert forward.demo()["mode"] == "synthetic_offline"
    assert not list(tmp_path.iterdir())
    assert forward.main(["verify"]) == 1


def test_august_replay_reconciles_with_independent_shares_and_cash():
    """Optional local integration. No downloads in a clean checkout."""
    folder = forward.HOME / "replay" / "august-2026"
    if not (folder / "latest.json").exists():
        pytest.skip("local August replay unavailable")
    digest = load(folder / "latest.json")["id"]
    path = folder / "evidence" / f"{digest}.json"
    assert sha(path.read_bytes()) == digest
    bundle = load(path)
    summary = {(r["market"], r["symbol"], r["model"]): r for r in bundle["summary"]["models"]}
    assert len(summary) == len(bundle["evidence"]) * len(forward.MODELS)
    calendars = {}
    for instrument, evidence in bundle["evidence"].items():
        market, symbol = evidence["market"], evidence["symbol"]
        feed = folder / "feeds" / f"{instrument}.json"
        assert sha(feed.read_bytes()) == evidence["feed_sha256"]
        prices = {r[0]: (float(r[1]), float(r[2])) for r in load(feed)["rows"]}
        k = forward.BPS[market] / 10_000
        assert sorted(evidence["models"]) == sorted(forward.MODELS)
        for model, trace in evidence["models"].items():
            assert trace["rows"] == 378 and trace["max_error"] <= 1e-9
            dates = tuple(r["date"] for r in trace["daily"])
            assert dates == calendars.setdefault(market, dates)
            previous_nav, cash, shares, peak, dd = 1., 1., 0., 1., 0.
            for row in trace["daily"]:
                assert row["signal"] < row["date"]
                op, close = prices[row["date"]]
                weight = row["target"]
                old_value = shares * op
                gross = cash + old_value
                sign = 1 if gross * weight >= old_value else -1
                units = (gross + sign*k*old_value)*weight / (1 + sign*k*weight) / op
                cash -= (units - shares)*op + abs(units - shares)*op*k
                shares = units
                nav = cash + close*shares
                peak = max(peak, nav)
                dd = min(dd, nav/peak - 1)
                assert np.isclose(nav/previous_nav - 1, row["net"], atol=1e-10, rtol=0.)
                previous_nav = nav
            result = summary[market, symbol, model]
            assert result["days"] == len(dates)
            assert result["net_return"] == pytest.approx(previous_nav - 1, abs=1e-9)
            assert result["drawdown"] == pytest.approx(dd, abs=1e-9)
            assert result["baseline_return"] == summary[market, symbol, "naive"]["net_return"]
