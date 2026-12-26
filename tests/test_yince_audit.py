import json
from collections import Counter

import numpy as np
import pandas as pd
import pytest

from core.composite_cn_a import (
    build_cn_composite_decisions, fit_cn_composite_model, map_score_to_long_only_position,
)
from yince import audit, legacy


def test_mutation_matrix_has_clean_controls_and_group_coverage():
    out = audit.run_suite()
    json.dumps(out, allow_nan=False)
    assert (out["tp"], out["fp"], out["tn"], out["fn"]) == (50, 0, 13, 0)
    assert Counter(c["category"] for c in out["cases"] if c["expected"]) == {
        "leakage": 20, "behavior": 10, "execution": 10, "comparison": 10}
    for case in out["cases"]:
        assert case["expected"] == case["detected"], case["name"]


def test_future_outlier_cannot_rewrite_calibrated_decisions():
    frame = pd.DataFrame({"score": [0, 1, 2, 10]})
    old = audit.prefix_check(legacy._global_scale, frame, [3])
    assert old["changed"] == 2
    assert old["first_changed"] == 1
    for method in ("linear_clip", "quantile_5bin", "tanh_smooth"):
        proof = audit.prefix_check(
            lambda d: map_score_to_long_only_position(d.score, method=method, score_bounds=(0, 2)),
            frame, [1, 2, 3],
        )
        assert proof["changed"] == 0
        assert proof["checked"] == 6


def test_scores_match_training_transform_with_intercept_and_interactions():
    from sklearn.linear_model import Ridge
    from sklearn.preprocessing import StandardScaler

    rng = np.random.default_rng(984)
    series = pd.DataFrame({"x": rng.normal(25, 7, 100), "y": rng.normal(-10, 3, 100)})
    labels = series.x * .003 + series.y * .002 + .1
    train = series.iloc[:80]
    model = fit_cn_composite_model(train, labels, factor_cols=["x", "y"], interaction_terms=[("x", "y")])
    data = series.assign(interaction=series.x * series.y)
    scaler = StandardScaler().fit(data.iloc[:80])
    ridge = Ridge(alpha=1.0).fit(scaler.transform(data.iloc[:80]), labels.iloc[:80])
    expected = ridge.predict(scaler.transform(data))
    np.testing.assert_allclose(model.compute_score(series), expected, atol=1e-10)
    np.testing.assert_allclose(model.score_bounds, np.quantile(expected[:80], [.05, .95]))
    test = series.iloc[80:].copy()
    batch = build_cn_composite_decisions(test, model)
    individual = [build_cn_composite_decisions(test.iloc[[i]], model)[0] for i in range(len(test))]
    np.testing.assert_allclose([p.final_position for p in batch], [p.final_position for p in individual])
    assert not audit.behavior_check([p.final_position for p in batch])
    with pytest.raises(ValueError, match="observed"):
        fit_cn_composite_model(train, labels.iloc[:10], factor_cols=["x", "y"])
    with pytest.raises(ValueError, match="dispersion"):
        fit_cn_composite_model(train, labels * 0, factor_cols=["x", "y"])


def test_audit_flags_missing_evidence_and_nonfinite_outputs():
    frame = pd.DataFrame({"signal": [1., 2., 3., 4.]})
    with pytest.raises(ValueError, match="Nonfinite"):
        audit.prefix_check(lambda df: df.signal.shift(-1), frame)
    with pytest.raises(ValueError, match="Output index"):
        audit.prefix_check(lambda df: df.signal.iloc[::-1], frame)
    with pytest.raises(ValueError, match="prefix"):
        audit.prefix_check(lambda df: df.signal, frame, [])
    assert audit.reproducibility_check({}, {}) == ["missing_lock"]
    assert audit.reproducibility_check({"a": "h"}, {}) == ["lock_a"]
    assert audit.split_check("2024-01-01", "2024-01-02", "2024-01-01", "2024-01-02") == ["label_boundary"]
    assert audit.quality_check(pd.DataFrame({"date": ["2024-01-05", "2024-01-03"],
                                           "close": [100., 101.]})) == ["invalid_calendar"]


def test_pair_check_requires_same_bar_dates_even_if_counts_match():
    a = pd.DataFrame({"date": [1, 2], "symbol": ["01", "01"], "rate": [0, 0]})
    assert not audit.paired_check(a, a.iloc[::-1], equal=["rate"])
    assert audit.paired_check(a, a.assign(date=[1, 3]), equal=["rate"]) == ["mismatched_keys"]
    assert audit.paired_check(a, a.assign(rate=2), equal=["rate"]) == ["mismatched_rate"]


def test_replay_is_paired_and_keeps_net_execution_independently_rebuildable(tmp_path):
    config = legacy._load(legacy.CONFIG)
    rng = np.random.default_rng(379)
    dates = pd.bdate_range("2019-01-01", periods=1090)
    frames = {}
    for name in ["000001", "000002"]:
        close = 100 * np.exp(rng.normal(0, .01, len(dates)).cumsum())
        frames[name] = pd.DataFrame(dict(symbol=name, date=dates, close=close, open=close,
                                         high=close * 1.02, low=close * .98, volume=rng.uniform(500, 1000, len(close))))
    data = dict(start=dates[0].date().isoformat(), end=dates[-1].date().isoformat(),
                snapshot_sha256="sample", manifest_sha256="sample")
    out = legacy._correct(config, frames, data, tmp_path)
    daily = pd.read_parquet(tmp_path / "paired_daily.parquet")
    assert out["corrected_groups"] == 6 and out["corrected_rows"] == len(daily)
    assert out["corrected_changed_prefix"] == 0 and out["corrected_checked_prefix"] > 0
    for m in legacy._load(tmp_path / "models.json"):
        assert m["fit_end"] < m["label_end"] < m["test_start"]
    for _, g in daily.groupby(legacy.KEYS):
        for strategy in out["comparison"]:
            t = g[f"{strategy}_target"].to_numpy()
            pos = np.r_[0., t[:-2], t[-3]]
            move = g.open.shift(-1).div(g.open).sub(1).fillna(0)
            net = pos * move - .0008 * np.abs(np.diff(pos, prepend=0.))
            np.testing.assert_allclose(g[f"{strategy}_position"], pos)
            np.testing.assert_allclose(g[f"{strategy}_net"], net)


def test_archive_guard_rejects_unlocked_inputs_and_output_escape(tmp_path):
    config = legacy._load(legacy.CONFIG)
    config["horizon_days"] += 1
    path = tmp_path / "variant.json"
    path.write_text(json.dumps(config))
    with pytest.raises(ValueError, match="frozen"):
        legacy.run(path)
    with pytest.raises(ValueError, match="directory name"):
        legacy.run(output_subdir="../composite_cn_a")


def test_panel_quality_distinguishes_unknown_from_zero_and_detects_violations():
    from model_test.cn_a_factor_panel import validate_panel_quality, get_factor_metadata_registry
    config = legacy._load(legacy.CONFIG)
    panel = pd.DataFrame({"date": pd.date_range("2020-01-01", periods=3), "symbol": "000001"})
    metadata = get_factor_metadata_registry()
    q = validate_panel_quality(panel, config, metadata)
    assert q.forward_looking_violations is None
    assert "prefix_check_unavailable" in q.quality_flags
    panel.attrs["prefix_probe"] = {"checked": 10, "changed": 4}
    q = validate_panel_quality(panel, config, metadata)
    assert q.status == "failed" and q.forward_looking_violations == 4
