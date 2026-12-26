"""Anonymous offline exports count actions, never unique users or free text."""
import json

from scripts.yince_feedback import summarize


def test_trial_exports_are_aggregated_locally(tmp_path):
    complete = dict(schema=1, elapsed=20,
                    firstActions=dict(market=1, model=2, probe=9, forward=10, agent=16),
                    feedback="private comment")
    partial = dict(schema=1, elapsed=9, firstActions=dict(market=9))
    for index, export in enumerate([complete, partial, complete]):
        (tmp_path / f"yince-feedback-{index}.json").write_text(
            json.dumps(export), encoding="utf8")
    assert summarize(tmp_path) == {
        "exports": 2, "completed": 1, "identical_copies": 1, "rejected": 0,
        "actions": {"market": 2, "model": 1, "probe": 1, "forward": 1},
        "median_seconds_to_export": 14.5,
    }


def test_invalid_timestamps_and_unrelated_files(tmp_path):
    (tmp_path / "other.json").write_text("{}", encoding="utf8")
    for index, payload in enumerate([
        '{"schema":1,"elapsed":7,"firstActions":{"market":8}}',
        '{"schema":1,"elapsed":false,"firstActions":{}}',
        '{"schema":1,"elapsed":2,"firstActions":{"probe":-1}}',
        '{', " " * 64001,
    ]):
        (tmp_path / f"yince-feedback-{index}.json").write_text(payload, encoding="utf8")
    result = summarize(tmp_path)
    assert result["exports"] == 0
    assert result["rejected"] == 5
    assert result["median_seconds_to_export"] is None
