"""Validation for the offline experiment, censored packets and local model protocol."""

import json

import numpy as np
import pandas as pd
import pytest

from yince import agent, agent_model, agent_study
from yince.agent_tasks import tasks


def test_study_fills_at_next_open_and_charges_both_sides():
    example = pd.DataFrame({"open": [50.0, 10.0, 11.0, 12.0]})
    pnl, turnover = agent_study.execute(example, [1.0, 0.5], 0, 2, fee=0.01)
    np.testing.assert_allclose(pnl, [0.1 - 0.01, 0.5 * (12 / 11 - 1) - 0.01])
    np.testing.assert_allclose(turnover, [1, 1])
    with pytest.raises(ValueError, match="horizon"):
        agent_study.execute(example, [1, 1, 0], 0, 3)


def test_preregistered_study_seals_test(monkeypatch):
    raw = agent_study.prices("AAPL")
    original = agent_study.study(symbols=["AAPL"])
    changed = raw.copy()
    changed.loc[570:575, ["open", "close"]] *= 1.8
    monkeypatch.setattr(agent_study, "prices", lambda _: changed)
    updated = agent_study.study(symbols=["AAPL"])
    assert original["lock"]["lookback"] == updated["lock"]["lookback"]
    assert (
        original["lock"]["validation_by_symbol"]
        == updated["lock"]["validation_by_symbol"]
    )
    assert original["lock_sha256"] != updated["lock_sha256"]
    assert original["blocks"][0] != updated["blocks"][0]
    assert len(updated["blocks"]) == 4
    with pytest.raises(ValueError, match="prefix"):
        agent_study.validation_scores(raw, "momentum")
    with pytest.raises(ValueError):
        agent_study.study("make up a new strategy")


def test_study_review_cannot_override_safety_gate():
    class Optimist:
        name = "fixture"
        digest = "test"

        def ask(self, role, prompt, choices):
            if "hypothesis" in prompt:
                assert "blocks" not in prompt
                return {"choice": "momentum"}
            return {"choice": "supported"}

    result = agent_study.study(model=Optimist())
    assert not result["roles"]["reviewer"]["agrees_with_gate"]
    assert result["verdict"] == "insufficient"
    with pytest.raises(ValueError, match="Planner"):
        agent_study.study("mean reversion volatility", model=Optimist())
    assert (
        agent_study.review([{"delta": 0.1, "affected": 12, "dd_ok": True}] * 4)[
            "verdict"
        ]
        == "supported"
    )
    assert (
        agent_study.review([{"delta": -0.1, "affected": 12, "dd_ok": True}] * 4)[
            "verdict"
        ]
        == "stop"
    )


def test_benchmark_observations_and_scores(tmp_path):
    cases = tasks()
    assert len({t.family for t in cases}) == 7
    assert len({t.key for t in cases}) == 14
    probes = {t.key: t.probe() for t in cases}
    assert probes["replay.0"]["mismatched_days"] == 0
    assert probes["replay.1"]["mismatched_days"] > 0
    assert any(probes["time.0"]["changed_past_decisions"])
    assert not any(probes["time.1"]["changed_past_decisions"])
    assert probes["gate.0"]["noninferior_blocks"] == 1
    assert probes["gate.1"]["noninferior_blocks"] == 2
    summary = agent.benchmark(tmp_path)
    assert agent.verify(tmp_path) == 56
    assert all(x["tokens"] is None for x in summary["conditions"])
    assert all(x["replay_rate"] == 1 for x in summary["conditions"])
    summary["conditions"][0]["successes"] = 400
    (tmp_path / "summary.json").write_text(json.dumps(summary), encoding="utf8")
    with pytest.raises(ValueError, match="mismatch"):
        agent.verify(tmp_path)


def test_local_model_budget_and_answer_isolation(tmp_path):
    class FirstOption:
        name = "fixture"
        digest = "test"
        version = "test"
        count = 0

        def ask(self, role, prompt, choices):
            self.count += 1
            assert "expected" not in prompt and "adverse" not in prompt
            assert ("proposal" in prompt) == (self.count % 2 == 0)
            return {
                "choice": choices[0],
                "basis": "first option",
                "input_tokens": 10,
                "output_tokens": 5,
            }

    mock = FirstOption()
    summary = agent.benchmark(tmp_path, mock)
    assert mock.count == 4 * 14 * 2 * 2
    for row in summary["conditions"]:
        assert row["tokens"] == 14 * 2 * 15 == row["replay_tokens"]
        assert row["tasks"] > row["successes"] > 0
        assert row["tool_calls"] == (14 if row["id"].endswith("_tools") else 0)
    assert agent.verify(tmp_path) == 56


def test_ollama_disallows_cloud_and_counts_invalid_responses(monkeypatch):
    def request(path, payload=None):
        if path == "tags":
            return {
                "models": [{"name": "test:1", "size": 100_000_000, "digest": "test"}]
            }
        if path == "show":
            return {"model_info": {"family": "test"}}
        if path == "version":
            return {"version": "test"}
        assert path == "chat" and payload["stream"] is False
        return {
            "done_reason": "length",
            "message": {"content": "{"},
            "prompt_eval_count": 80,
            "eval_count": 80,
        }

    monkeypatch.setattr(agent_model, "_request", request)
    with pytest.raises(ValueError):
        agent_model.Ollama("test:cloud")
    reply = agent_model.Ollama("test:1").ask("test", {}, ["a", "b"])
    assert reply["choice"] is None and reply["output_tokens"] == 80


def test_study_cli_and_distinct_lock(tmp_path):
    assert agent.main(["study", "--out", str(tmp_path)]) == 0
    a = json.loads((tmp_path / "study.json").read_text(encoding="utf8"))
    assert (
        agent.main(
            [
                "study",
                "--hypothesis",
                "Does high-volatility sizing help reversion?",
                "--out",
                str(tmp_path),
            ]
        )
        == 0
    )
    b = json.loads((tmp_path / "study.json").read_text(encoding="utf8"))
    assert a["lock_sha256"] != b["lock_sha256"]
    assert len(list(tmp_path.glob("study-*.json"))) == 2
    for result in (a, b):
        assert result["lock_sha256"] == agent_study.digest(result["lock"])
        assert len(result["lock"]["validation_by_symbol"]) == 3


def test_independent_verifier_refuses_changed_tool_evidence(tmp_path):
    summary = agent.benchmark(tmp_path)
    path = tmp_path / summary["run_id"] / "single_tools-time.0-0.json"
    row = json.loads(path.read_text(encoding="utf8"))
    row["calls"][0]["prompt"]["tool"]["changed_past_decisions"] = [0, 0, 0]
    path.write_text(json.dumps(row), encoding="utf8")
    with pytest.raises(ValueError, match="Prompt"):
        agent.verify(tmp_path)
