# 03 · CN_A Composite-Only

## Why this line started

The factor research moved from US assumptions toward market-native CN_A context. The question was whether a Composite built from technical and CN_A market factors could be a reproducible research object and outperform the original SM/FSM baselines under one unified comparison.

## Frozen scope

- Market: CN_A only; conclusions cannot be generalized to US or other markets.
- Universe: `full_cn_a_admission_60` / the frozen CN_A comparison universe.
- Factors: 10 technical factors plus 13 market-native factors with explicit lineage.
- Horizon: 20 trading days.
- Execution: 3 bps commission + 5 bps slippage; source-net returns, no recharge.
- Comparison: `composite_only`, `sm`, and `fsm` under the planned common execution protocol. Archived coverage differed.
- Admission: Sharpe better than baseline, fold consistency at least 75%, at least one risk improvement, unified config, and traceable manifest.

## Research flow

1. Define explicit market-factor context and prohibit implicit SPY/VIX reads in CN_A.
2. Build and validate the CN_A factor panel, schema, quality report, lineage, and hashes.
3. Train Composite weights only against real 20-day forward returns.
4. Run long-only position mapping and fold-level execution comparison.
5. Compare Composite against SM/FSM with the same folds, cost, universe, and return field.
6. Apply the predeclared admission gate and preserve the failed mock-target attempt as a warning.

## Key decisions and ideas

- Market factors must be market-native and point-in-time; US artifacts cannot silently substitute for CN_A context.
- The initial random-noise target was invalid research input. It was corrected to real forward returns before accepting performance conclusions.
- Composite has its own learned direction and is evaluated as `composite_only` before any advisory overlay.
- A passed research gate is not a production review.

## Result

**Correction, 2026-12-27.** All 100,402 archived positions equaled 50%. Fixed half exposure exactly reproduces the daily net series. Only 15 symbol-windows matched the two controls. The archived 0.5972 is a diagnostic of fixed exposure. The attribution to the model and historical gate pass have been withdrawn.

A separate paired replay calibrated only on training data, used a different date range and executed at the next observed open. Across 180 matched symbol-windows, mean Sharpe was 0.2962 for Composite and 0.3234 for fixed half. See the [reproduction and limitations](../../docs/yince-audit.md).

## Gate and current status

The current status is `not_admitted`. No model improvement has been established.

## Problems and future work

The frozen pool and adjusted prices have selection and revision risks. The research replay does not enforce all exchange rules. No advisory layer has been admitted.

## Source files

- Phase records: [`phase 1`](plans/cn_a_factor_composite_phase1.md), [`phase 2`](plans/cn_a_factor_composite_phase2.md), [`phase 3`](plans/cn_a_factor_composite_phase3.md), [`phase 4 fixed`](plans/cn_a_factor_composite_phase4_fixed.md), [`phase 6`](plans/cn_a_factor_composite_phase6.md)
- Comparison report: [`cn_a_factor_composite_phase6.md`](plans/cn_a_factor_composite_phase6.md)
- Config: `model-test/configs/composite_cn_a.json`
- Runners: `model-test/build_cn_a_factor_panel.py`, `run_cn_a_baseline.py`, `run_cn_a_composite.py`, `compare_cn_a_composite_v2.py`
- Research modules retained at import paths: `core/cn_a_market_factors.py`, `core/market_factor_context.py`, `core/composite_cn_a.py`
- Evidence root: `model-test/outputs/composite_cn_a/` and `model-test/outputs/cn_a_factor_composite_comparison/`

## Reproduction boundary

Run `python -m yince legacy` with the original snapshot and archive. The paired correction and attribution audit write to `model-test/outputs/yince/legacy/`. The historical folders remain untouched.
