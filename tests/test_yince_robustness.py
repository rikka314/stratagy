"""Independent checks of daily execution reconstruction and matched inference."""

import json

import numpy as np
import pytest

from yince.robustness import (
    DEFAULT, analyze, block_estimates, holm, paired_bootstrap, paired_weights, publish, reconstruct,
)


def test_holm_step_down_with_ties_and_unsorted_rows():
    original = [.04, .001, .016, .016, .9]
    np.testing.assert_allclose(holm(original), [.08, .005, .064, .064, .9])
    np.testing.assert_allclose(holm([.6, .7]), [1., 1.])
    for bad in [-.1, np.nan, 1.1]:
        with pytest.raises(ValueError):
            holm([.3, bad])


def test_publication_preserves_previous_result_on_bad_numbers(tmp_path):
    file = tmp_path / "robustness" / "summary.json"
    publish({"fingerprint": "frozen", "comparisons": {20: []}}, file)
    previous = file.read_bytes()
    with pytest.raises(ValueError):
        publish({"comparisons": {20: [np.nan]}}, file)
    assert previous == file.read_bytes()
    assert json.loads(previous)["comparisons"]["20"] == []


def test_rebuild_entry_missing_session_and_liquidation():
    weights = [[.5], [.5], [1.]]
    changes, trades, net = reconstruct(weights, [100, np.nan, 105, 99.75], .001)
    np.testing.assert_allclose(changes, [0, .05, -.05])
    np.testing.assert_allclose(trades.ravel(), [.5, .5, 1.])
    np.testing.assert_allclose(net.ravel(), [-.0005, .0245, -.051])
    for missing in ([100, 100, 105, np.nan], [np.nan, 100, 105, 120]):
        with pytest.raises(ValueError):
            reconstruct(weights, missing, .001)
    with pytest.raises(ValueError, match="trade on missing"):
        reconstruct([[.2], [.6]], [100, np.nan, 105], .001)


def test_circular_date_counts_do_not_change_means_for_whole_fold():
    rng = np.random.default_rng(0)
    all_dates = paired_weights(13, 13, 7, rng)
    np.testing.assert_allclose(all_dates, np.full((7, 13), 1/13))
    w = paired_weights(13, 3, 25, rng)
    np.testing.assert_allclose(w.sum(axis=1), 1)
    np.testing.assert_allclose(w*13, np.round(w*13))
    assert np.any(w > 1/13)
    with pytest.raises(ValueError):
        paired_weights(10, 11, 25, rng)


def test_matching_uses_each_symbol_and_each_bootstrap_draw():
    control = np.array([[.01, .5], [.04, -.12], [-.01, .02]])
    exposure = np.array([[[.1], [.7]], [[.5], [.8]], [[.4], [.2]]])
    sample = np.array([[1/3, 1/3, 1/3], [1., 0., 0.]])
    net = exposure * control[:, :, None]
    result = block_estimates(net, exposure, control, sample)
    assert result[0, 2, 0] == pytest.approx(
        net.mean() - np.mean(control.mean(axis=0) * exposure.mean(axis=0).ravel()))
    assert result[1, 2, 0] == pytest.approx(0.)
    assert result[1, 0, 0] == pytest.approx(net[0].mean() - control[0].mean())


def test_paired_bootstrap_identical_strategies_and_positive_control():
    control = np.random.default_rng(7).normal(size=(30, 3)) * .02
    pos = np.full((30, 3, 2), .5)
    net = control[:, :, None] * pos
    net[:, :, 1] += .01
    args = ([(net, pos, control)], ["identical", "different"])
    samples = paired_bootstrap(*args, block=5, repetitions=199)
    assert samples == paired_bootstrap(*args, block=5, repetitions=199)
    for row in samples:
        if row["control"] in ("Half", "Matched"):
            if row["model"] == "identical":
                assert row["p"] == 1 and abs(row["delta"]) < 1e-12
            else:
                assert row["p"] == .005 and row["lower"] > 0.
                assert row["delta"] == pytest.approx(2.52)


def test_local_full_run_matches_all_frozen_opening_prices_and_positions():
    if not DEFAULT.exists():
        pytest.skip("frozen full-run outputs not distributed")
    summary = json.loads(DEFAULT.read_bytes())
    result = analyze(repetitions=50, lengths=(20,))
    assert result["fingerprint"] == summary["fingerprint"]
    expected = 0
    for m in summary["markets"]:
        market = result["markets"][m["market"]]
        assert market["series"] == m["symbol_days"] * len(m["metrics"])
        assert market["max_error"] < 1e-10
        expected += 3 * (len(m["metrics"]) - 2)
    assert len(result["comparisons"][20]) == expected
    assert all(1. >= row["holm"] >= row["p"] for row in result["comparisons"][20])


def test_modified_manifest_or_daily_rows_are_rejected(tmp_path):
    if not DEFAULT.exists():
        pytest.skip("frozen full-run outputs not distributed")
    sample = json.loads(DEFAULT.read_bytes())
    base = tmp_path / sample["run"]
    base.mkdir()
    primary = tmp_path / "summary.json"
    sample["markets"][0]["metrics"][0]["total"] = -1.
    primary.write_text(json.dumps(sample))
    with pytest.raises(ValueError, match="modified full summary"):
        analyze(primary)
    primary.write_bytes(DEFAULT.read_bytes())
    (base / "summary.json").write_bytes(primary.read_bytes())
    (base / "US-daily.csv.gz").write_bytes(b"not a panel")
    with pytest.raises(ValueError, match="daily hash mismatch"):
        analyze(primary)
