"""Offline acceptance checks for the public SDK, reproducibility and FastAPI."""

from __future__ import annotations

import asyncio
from copy import deepcopy
import json
import os
from pathlib import Path
import re
import socket

import numpy as np
import pandas as pd
import pytest

from yince import AuditSuite, Experiment
from yince.__main__ import main
from yince.benchmark import trade, verify
from yince.data import demo


# Fixed synthetic fixtures, never a research performance target. Columns are
# cumulative net return, max drawdown and sum of daily mean absolute turnover.
QUICK = {
    "Buy & Hold": (0.003089373516, -0.161971670242, 6.0),
    "Half": (0.003740505326, -0.084069008701, 3.0),
    "Vol target": (0.011316037540, -0.083069479750, 6.724893646349),
    "Momentum": (0.088034618786, -0.051013539543, 18.666666666667),
    "Reversion": (0.031199458932, -0.114905939971, 38.0),
}


@pytest.fixture(scope="module")
def quick(tmp_path_factory):
    folder = tmp_path_factory.mktemp("publication")

    def deny(*_args, **_kwargs):
        pytest.fail("The quick CLI must not access the network")

    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(socket.socket, "connect", deny)
        patch.setattr(socket, "getaddrinfo", deny)
        assert main(["benchmark", "--preset", "quick", "--output", str(folder)]) == 0
        first = json.loads((folder / "quick" / "summary.json").read_text(encoding="utf8"))
        assert main(["benchmark", "--preset", "quick", "--output", str(folder)]) == 0
        second = json.loads((folder / "quick" / "summary.json").read_text(encoding="utf8"))
        assert first["run"] != second["run"]
        assert first["fingerprint"] == second["fingerprint"]
        for item in [first, second]:
            verify(folder / "quick" / item["run"] / "summary.json")
        verify(folder / "quick" / "summary.json")
    return folder, second


def test_quick_reproduces_fixed_metrics_without_a_feed(quick):
    folder, result = quick
    assert result["source"] == "synthetic"
    m, = result["markets"]
    assert (m["included"], m["universe"], m["sessions"], m["symbol_days"]) == (3, 3, 189, 567)
    assert (m["dates"][0], m["dates"][-1]) == ("2021-09-10", "2022-06-01")
    assert not m["excluded"] and len(m["folds"]) == 3
    assert len(m["checks"]) == 9 and all(p["max_error"] < 1e-8 for p in m["checks"])
    assert {row["model"] for row in m["metrics"]} == set(QUICK)
    for row in m["metrics"]:
        expected = QUICK[row["model"]]
        np.testing.assert_allclose([row[k] for k in ("total", "drawdown", "turnover")],
                                   expected, atol=1e-9, rtol=0)
        assert row["cost"] == pytest.approx(expected[2] * 0.0003)
        assert row["cost4x_total"] < row["cost2x_total"] < row["total"]
        assert np.prod(1 + np.array(row["fold_returns"])) - 1 == pytest.approx(row["total"])
        if row["model"] == "Half":
            assert row["ci"] == [0, 0]
    audit = json.loads((folder / "audit" / "summary.json").read_text(encoding="utf8"))
    assert (audit["tp"], audit["fp"], audit["tn"], audit["fn"]) == (50, 0, 13, 0)


def test_quick_equal_weight_returns_rebuilt_from_original_prices(quick):
    folder, result = quick
    m = result["markets"][0]
    output = folder / "quick" / result["run"]
    daily = pd.read_csv(output / "US-daily.csv.gz", parse_dates=["date"])
    assert not daily.duplicated(["symbol", "date"]).any()
    assert daily.groupby("date").size().eq(3).all()
    expected = []
    frames = demo()
    for fold in m["folds"]:
        moves = pd.concat([f.loc[fold["start"]:fold["end"], "open"].pct_change(fill_method=None)
                           for f in frames.values()], axis=1).iloc[1:].mean(axis=1)
        assert len(moves) == 63
        # Enter once and liquidate once in each fold.
        moves.iloc[[0, -1]] -= 0.0003
        expected.extend(moves)
    observed = daily.groupby("date")[["net|Buy & Hold", "net|Half"]].mean()
    np.testing.assert_allclose(observed["net|Buy & Hold"], expected, atol=1e-11, rtol=0)
    np.testing.assert_allclose(observed["net|Half"], np.array(expected) / 2, atol=1e-11, rtol=0)


@pytest.mark.parametrize("mutation", ["code", "runtime", "summary", "empty_inventory", "daily", "report"])
def test_verification_detects_changed_evidence(tmp_path, quick, mutation):
    import shutil

    folder, result = quick
    src = folder / "quick" / result["run"]
    dst = tmp_path / result["run"]
    shutil.copytree(src, dst)
    obj = deepcopy(result)
    if mutation == "code":
        obj["code"]["core/indicators.py"] = "other-version"
    elif mutation == "runtime":
        obj["packages"]["pandas"] = "other-version"
    elif mutation == "summary":
        obj["markets"][0]["metrics"][1]["total"] += .02
    elif mutation == "empty_inventory":
        obj["artifacts"] = {}
    elif mutation == "report":
        (dst / "report.html").write_text("different report", encoding="utf8")
    else:
        (dst / "US-daily.csv.gz").write_bytes(b"invalidated")
    path = dst / "summary.json"
    path.write_text(json.dumps(obj), encoding="utf8")
    with pytest.raises(ValueError):
        verify(path)


def test_trade_executes_previous_observation_and_respects_missing_opens():
    dates = pd.bdate_range("2025-01-01", periods=6)
    observed = dates.delete(3)
    prices = pd.DataFrame({"open": [99., 100., 110., 99., 108.9]}, index=observed)
    signals = pd.DataFrame({"model": [1., .5, .25, 1., 1.]}, index=observed)
    pos, turns, net, move = trade(prices, signals, dates[1:], .01)
    np.testing.assert_allclose(pos.model, [1, .5, .5, .25])
    np.testing.assert_allclose(move, [.1, 0, -.1, .1])
    np.testing.assert_allclose(turns.model, [1.5, 0, .25, .25])
    np.testing.assert_allclose(net.model, [.085, 0, -.0525, .0225])
    with pytest.raises(ValueError):
        trade(prices, signals.assign(model=np.nan), dates[1:], .01)
    with pytest.raises(ValueError):
        trade(prices.iloc[:-1], signals.iloc[:-1], dates[1:], .01)


def test_sdk_custom_uses_declared_market_and_exports_self_contained_report(tmp_path):
    def custom(frame):
        return (frame.close.pct_change(7) > 0).astype(float)

    bars = demo()["SIM-A"]
    result = Experiment(market="CN_A", strategy=custom, data=bars).run()
    report = AuditSuite().evaluate(result)
    assert report.passed and report.show_failures() == []
    assert result.summary["source"] == "supplied"
    assert result.summary["markets"][0]["cost_rate"] == pytest.approx(.0008)
    assert set(result.compare_baselines().index) == set(QUICK) | {"Custom"}
    for group in result.daily.groupby("fold"):
        days = pd.DatetimeIndex(group[1]["date"])
        np.testing.assert_allclose(group[1]["position|Custom"], custom(bars).shift(2).loc[days])
    path = result.export_report(tmp_path / "report.html")
    data = path.read_text(encoding="utf8")
    assert "Custom" in data and "CN_A" in data and result.summary["fingerprint"] in data
    assert not re.search(r"(?:href|src)=['\"]https?://", data)


@pytest.mark.parametrize("fn", [
    lambda f: f.close.rank(pct=True),
    lambda f: (f.close.shift(-1) > f.close).astype(float),
    lambda f: f.close.iloc[::-1] * 0.0,
    lambda f: np.ones(len(f) - 1),
    lambda f: np.full(len(f), np.nan),
    lambda f: np.full(len(f), 1.01),
])
def test_sdk_rejects_noncausal_or_invalid_strategies(fn):
    with pytest.raises(ValueError):
        Experiment(strategy=fn, data=demo()["SIM-A"]).run()


def test_sdk_passive_controls_and_a_static_window_are_not_global_model_failure():
    suite = AuditSuite()
    clean = suite.evaluate(Experiment().run())
    assert clean.passed
    assert any("Momentum" in message for message in clean.warnings)
    failed = suite.evaluate(Experiment(strategy=lambda f: np.full(len(f), .5)).run())
    assert not failed.passed and any("constant" in m for m in failed.failures)


def test_sdk_detects_table_summary_and_date_mutations():
    result = Experiment().run()
    for col in ("date", "symbol", "net|Reversion", "turnover|Half"):
        changed = deepcopy(result)
        if col == "date":
            changed.daily[col] += pd.Timedelta(days=1)
        elif col == "symbol":
            changed.daily[col] = changed.daily[col].str.lower()
        else:
            changed.daily.loc[0, col] += .01
        assert not AuditSuite().evaluate(changed).passed
    changed = deepcopy(result)
    changed.metrics.loc[0, "total"] += .5
    assert not AuditSuite().evaluate(changed).passed
    result.summary["markets"][0]["metrics"][0]["total"] += .5
    assert not AuditSuite().evaluate(result).passed


def _asgi_request(path, method="GET"):
    """Exercise actual ASGI routing/serialization without a network or httpx."""
    from api.main import app

    # Deliver the request once. Starlette can listen for disconnects while
    # FileResponse streams the SPA. A second immediate request starves that task.
    requested = False
    finished = asyncio.Event()
    events = []

    async def receive():
        nonlocal requested
        if not requested:
            requested = True
            return {"type": "http.request", "body": b"", "more_body": False}
        await finished.wait()
        return {"type": "http.disconnect"}

    async def send(event):
        events.append(event)
        if event["type"] == "http.response.body" and not event.get("more_body"):
            finished.set()

    scope = dict(type="http", asgi={"version": "3.0"}, http_version="1.1", scheme="http",
                 path=path, raw_path=path.encode(), query_string=b"", root_path="",
                 headers=[], method=method, client=("127.0.0.1", 19001), server=("localhost", 80))
    asyncio.run(asyncio.wait_for(app(scope, receive, send), timeout=30))
    assert finished.is_set()
    assert events[0]["type"] == "http.response.start"
    return events[0]["status"], b"".join(e.get("body", b"") for e in events[1:])


def test_lab_read_only_api_serves_real_quick_and_omits_source_metadata(monkeypatch, quick):
    from api import lab

    folder, expected = quick
    original = lab.publication
    monkeypatch.setattr(lab, "publication", lambda: original(folder))
    url = "/strategy/api/research/lab"
    status, body = _asgi_request(url)
    assert status == 200
    data = json.loads(body)
    assert set(data) == {"quick", "full", "audit", "legacy", "agent", "forward"}
    assert data["quick"]["fingerprint"] == expected["fingerprint"]
    assert data["quick"]["markets"][0]["metrics"] == expected["markets"][0]["metrics"]
    assert data["audit"]["tp"] == 50
    assert all(data[name] is None for name in ("full", "legacy", "agent", "forward"))
    assert b"source_hashes" not in body and b"artifacts" not in body
    assert _asgi_request(url, "POST")[0] in (404, 405)


def test_lab_malformed_or_private_artifacts_do_not_break_other_sections(tmp_path, monkeypatch):
    from api import lab

    original = lab.publication
    monkeypatch.setattr(lab, "publication", lambda: original(tmp_path))

    def publish(name, text):
        directory = tmp_path / name
        directory.mkdir(exist_ok=True)
        (directory / "summary.json").write_text(text, encoding="utf8")

    publish("full", '{"markets":[null]}')
    publish("forward", '{"live": {}, "replay": []}')
    publish("agent", '["incomplete"]')
    publish("quick", "{")
    publish("audit", '{"tp":50,"seconds":NaN}')
    publish("legacy", '{"fixed_positions":100402,"path":"sensitive-local-path","changed_prefix":41391}')
    status, body = _asgi_request("/strategy/api/research/lab")
    assert status == 200 and b"sensitive-local-path" not in body
    payload = json.loads(body)
    assert payload.pop("legacy") == {"fixed_positions": 100402, "changed_prefix": 41391}
    assert all(value is None for value in payload.values())


@pytest.mark.skipif(not os.environ.get("YINCE_TEST_DIST"), reason="Build frontend and set YINCE_TEST_DIST")
def test_built_lab_spa_and_hashed_assets_are_served_by_fastapi(monkeypatch):
    from api import main as api_main

    dist = Path(os.environ["YINCE_TEST_DIST"]).resolve()
    monkeypatch.setattr(api_main, "FRONTEND_DIST", dist)
    status, body = _asgi_request("/strategy/research-lab")
    assert status == 200 and body == (dist / "index.html").read_bytes()
    assets = re.findall(r'(?:src|href)="(/strategy/assets/[^"]+\.(?:js|css))"', body.decode("utf8"))
    assert any(name.endswith(".js") for name in assets)
    for name in assets:
        status, content = _asgi_request(name)
        assert status == 200 and content == (dist / "assets" / Path(name).name).read_bytes()
    bundles = [asset.read_bytes() for asset in (dist / "assets").glob("*.js")]
    assert all(any(token in bundle for bundle in bundles)
               for token in (b"/research-lab", b"/research/lab"))

def test_lab_public_release_excludes_positions_and_never_reads_live_data(tmp_path, monkeypatch):
    from api import lab
    target = tmp_path / "published.json"
    with pytest.raises(ValueError, match="Missing local studies"):
        lab.export_snapshot(target, tmp_path)
    assert not target.exists()
    fake = dict(full={"adjustment": {"total": 60}}, legacy={"rows": 10},
                agent={"loop": {"calls": 6}}, audit={"tp": 50}, quick=None,
                forward={"live": {"decisions": 16, "models": [{"symbol": "PRIVATE"}]}})
    monkeypatch.setattr(lab, "local_results", lambda base: fake)
    lab.export_snapshot(target, tmp_path)
    monkeypatch.setattr(lab, "local_results", lambda base: pytest.fail("read private results"))
    data = lab.publication(tmp_path)
    assert data["published_at"] and data["forward"]["live"] == {"decisions": 16, "models": []}
    assert "PRIVATE" not in target.read_text(encoding="utf8")
    data["forward"]["live"]["models"] = [{"symbol": "PRIVATE"}]
    target.write_text(json.dumps(data), encoding="utf8")
    with pytest.raises(ValueError, match="Invalid public snapshot"):
        lab.publication(tmp_path)

