"""Synthetic prices only. The CLI's historical holdout is never touched by tests."""

import json

import numpy as np
import pandas as pd
import pytest

from yince import researcher as r


class Scripted:
    name = "fake"
    digest = "abc"
    version = "fixture"

    def __init__(self, *actions):
        self.left = iter(actions)
        self.prompts = []

    def ask(self, role, prompt, choices):
        self.prompts.append(prompt)
        step = next(self.left)
        if step == "outage":
            raise OSError("temporary")
        return {
            "choice": step,
            "basis": "fixture",
            "input_tokens": 3,
            "output_tokens": 2,
        }


@pytest.fixture
def requests(monkeypatch):
    rng = np.random.default_rng(13)
    price = 100 * np.exp(
        np.cumsum(rng.normal(0.0015, np.repeat([0.012, 0.022], [320, 580])))
    )
    synthetic = pd.DataFrame(
        {
            "date": pd.date_range("2010-01-01", periods=900).strftime("%Y-%m-%d"),
            "open": price * 0.999,
            "close": price,
        }
    )
    calls = []

    def load(n):
        calls.append(n)
        return {s: synthetic.iloc[:n].copy() for s in r.SERIES}

    monkeypatch.setattr(r, "_load", load)
    return calls


def test_only_once_and_no_test_feedback(tmp_path, requests):
    bot = Scripted(
        "reversion",
        "try_unregistered_code",
        "full_5",
        "time_split",
        "outage",
        "mild_60",
        "cost_stress",
        "freeze",
    )
    result = r.run(r.QUESTION, bot, tmp_path)
    assert requests == [534, 900] and result["holdout_reads"] == 1
    assert result["calls"] == 8 and result["tokens"] == 35
    assert len(result["issues"]) == 3
    assert set(result["trials"]) == {"full_5", "mild_60"}
    assert bot.prompts[-1]["family"] == "momentum"
    assert "time_split" in bot.prompts[-1]["diagnostics"]
    assert "cost_stress" in bot.prompts[-1]["diagnostics"]
    assert not any("blocks" in prompt for prompt in bot.prompts)
    assert len(result["blocks"]) == 4
    folder = tmp_path / "momentum"
    assert r.verify(folder)["validated_calls"] == 8
    assert requests == [534, 900, 534]
    with pytest.raises(FileExistsError):
        r.run(r.QUESTION, bot, tmp_path)
    assert requests == [534, 900, 534]
    log = folder / "event-03.json"
    changed = json.loads(log.read_text(encoding="utf8"))
    changed["observed"]["affected"] = 12345
    log.write_text(json.dumps(changed), encoding="utf8")
    with pytest.raises(ValueError, match="trace"):
        r.verify(folder)


def test_budget_rejects_repeats_without_test(tmp_path, requests):
    bot = Scripted(
        "momentum",
        "full_20",
        "per_stock",
        "full_20",
        "full_20",
        "full_5",
        "mild_60",
        "mild_5",
    )
    result = r.run(r.QUESTION, bot, tmp_path)
    assert result["status"] == "budget_exhausted"
    assert len(result["trials"]) == 3 and len(result["issues"]) == 3
    assert result["holdout_reads"] == 0 and requests == [534]
    assert not (tmp_path / "momentum/test-claim.json").exists()


def test_stop_abandons_and_no_unsupported_study(tmp_path, requests):
    bot = Scripted("reversion", "full_20", "per_stock", "mild_20", "stop")
    with pytest.raises(ValueError):
        r.run("momentum or reversal volatility", bot, tmp_path)
    assert requests == []
    result = r.run("高波动率环境的均值回归风险预算", bot, tmp_path)
    assert result["status"] == "abstained"
    assert result["holdout_reads"] == 0 and requests == [534]


def test_accounting_mismatch_stops_before_test(tmp_path, requests, monkeypatch):
    original = r.execute

    def wrong(*args):
        net, trades = original(*args)
        return net + 0.001, trades

    monkeypatch.setattr(r, "execute", wrong)
    with pytest.raises(ValueError, match="Independent"):
        r.run(r.QUESTION, Scripted("momentum", "mild_20"), tmp_path)
    assert requests == [534]
