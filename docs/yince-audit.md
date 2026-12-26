# YINCE 研究审计与 A 股历史复核

原 A 股 Composite 归档的平均夏普 0.5972 可由固定半仓完整解释，撤回将其归因于因子预测或择时能力的结论。原始记录保留供追溯。

## 离线复核

在仓库根目录，用项目已经配置的 Python 环境执行。

```bash
python -m yince audit
python -m yince legacy
python -m pytest tests/test_yince_audit.py tests/test_composite_cn_a.py tests/test_cn_a_factor_panel.py
```

第一条只用固定种子的合成数据。第二条需要本地冻结目录 `model-test/outputs/full_cn_a_admission_60/`、`model-test/outputs/composite_cn_a/` 和原配置。源文件缺失、配置不符、快照摘要或历史文件摘要变化都会中止。Git 中不包含这些原始行情。没有原始归档时可用 `python -m yince benchmark --preset quick` 体验离线研究。

旧的三个命令入口 `model-test/run_cn_a_composite.py`、`model-test/run_cn_a_baseline.py` 和 `model-test/compare_cn_a_composite_v2.py` 现在调用同一次配对实验，任选其一即可。保留 `--config`，省略时读取 [原配置](../model-test/configs/composite_cn_a.json)。自定义的 CN_A 冻结快照配置须加 `--corrected-only`，跳过历史结论复核。配置需含 `universe`、`source_lock`、交易参数、仅做多的方向约束、技术因子与预测期。

旧比较命令的 `--output-subdir` 仍可用，输出根目录已移到 `model-test/outputs/yince/`。参数仅允许单级目录名，默认为 `legacy`，仅重跑默认为 `paired_cn_a`。同名 YINCE 目录内重新生成本次的文件，原研究目录只读。比较脚本重新计算所有策略，旧版的分开运行和拼接汇总表路径已停用。下游读取新目录中的 `summary.json` 与 `paired_metrics.csv`。

## 历史证据

1. 将旧模型的三个权重表作用于相同日期和股票的旧因子，逐项检查分数。99,990 种得分对应 100,402 个完全相同的 50% 仓位。
2. 从快照收盘价独立重建固定 50% 仓位日收益。与原程序相同，每组第一天收益缺失，在计算夏普时补零，后续不计换手。60 组的逐日最大绝对误差为零，单组夏普的最大绝对误差约为 2.22 × 10⁻¹⁶。三种策略按股票和折号对齐仅重叠 15 组。旧日收益序列中还发现 283 处相邻收盘价变化绝对值超过 50%，需要另查数据来源。
3. 另一个旧版本采用全测试段最小值和最大值映射。将同一批得分按每组中点截断后，前半段 50,188 个仓位有 41,391 个发生变化。用固定边界逐点映射重复检查，变化数为零。这项实验只比较映射对未来数据的依赖，独立于固定半仓的历史收益复算。

`archive_check.csv` 保存各组重建误差、异常价格计数和前缀差异。归档哈希由本次审查记录，只能验证与本次读取的字节一致。

## 修正实验

使用快照原始清单声明的 2021-05-12 至 2026-08-17 区间，包含 60 只 A 股。只从 OHLCV 重算十个技术因子，按每只股票截断重算，对比 330,720 个有效前缀特征单元。期间交易日期的并集分为四段，第一段仅训练，其余三段逐步扩展训练集。每折在测试前留出 20 个交易日隔离期，先截断训练数据再按股票计算从下一开盘至其后第 20 个交易日开盘的标签，丢弃不完整标签和预热期。

Ridge 使用固定的 α = 1。训练后将标准化系数转换回原单位，按绝对值 2 截断并对齐训练均值，连同截距和训练得分的第 5、95 百分位边界保存。测试阶段逐点线性映射并限制在 0 至 1。逐折逐股截断试验中，28,703 个被检查的早期目标在补入后续日期后无变化。

每折从现金开始。收盘决策在下一次有观测的开盘执行，以开盘至下次开盘收益减去当次绝对仓位变化乘 8 bps。末次开盘仅估值，未强平，不再下新订单。各股最后一条收益记零。SM 为短期动量标准分大于零，FSM 另要求成交量比率排名大于 0.5，沿用该历史分支的简化定义。五个模型逐日共享同一张价格表，包含 57,463 个股票日，每个模型 180 组。

| 模型 | 组均夏普 | 夏普中位数 | 平均最大回撤 | 平均仓位 |
|---|---:|---:|---:|---:|
| 满仓持有 | 0.3234 | 0.3926 | -38.53% | 99.69% |
| 固定半仓 | 0.3234 | 0.3926 | -21.25% | 49.84% |
| Composite | 0.2962 | 0.4317 | -22.41% | 41.96% |
| SM | 0.2473 | 0.2855 | -29.38% | 47.44% |
| FSM | 0.1514 | 0.1936 | -25.94% | 30.55% |

各组夏普使用日净收益均值除以样本标准差，乘以 √252，无风险利率设为零。表中是股票与时间窗口的等权统计，固定半仓与满仓因净收益成比例而有相同夏普。Composite 的均值低于固定半仓，中位数较高，未证明稳定超越。新旧实验区间、执行时点和计费方式不同，不宜计算相对原结果的绩效降幅。冻结股票池并未消除幸存者偏差，前复权数据可能包含事后修订，简化回放未处理涨跌停成交、停牌日估值、现金利息或完整实盘费率。结果仅用于诊断。

| `model-test/outputs/yince/legacy/` 下的文件 | 用途 |
|---|---|
| `summary.json` | 各项统计、源清单、代码和产物摘要、库版本 |
| `config.json` | 输入配置 |
| `models.json` | 训练与标签边界、每折权重、截距、校准阈值 |
| `paired_daily.parquet` | 目标、实持仓位、换手、开盘收益及净收益 |
| `paired_metrics.csv` | 每组每个策略的收益、风险和换手统计 |

## 单独调用审计工具

```python
from yince.audit import prefix_check, behavior_check, execution_check
from yince.data import demo

frame = demo()["SIM-A"]

def momentum(f):
    return (f.close.pct_change(20) > 0).astype(float)

proof = prefix_check(momentum, frame, cuts=[200, 350, 510])
issues = behavior_check(momentum(frame))
positions = momentum(frame)
held = positions.shift(1, fill_value=0)
move = (frame.open.shift(-1) / frame.open - 1).fillna(0)
net = held * move - held.diff().fillna(0).abs() * 0.0003
assert proof["changed"] == 0 and not issues
assert not execution_check(positions, move, net, 0.0003)
```

所有策略回调需重置内部状态，返回与输入同序、等长、有限的单列仓位。执行重建要求收益与生效日对齐，初始空仓，按单边变仓收费，不含自动强平。显式固定仓位对照应传 `allow_constant=True`。其他检查涵盖特征打乱的决策敏感性、时间顺序和价格质量、训练与标签边界、样本与费用配对以及复现摘要。特征响应是诊断信号，不代表因果贡献。

`model-test/outputs/yince/audit/summary.json` 列出合成测试的每个样例、预期与检测结果。当前为泄漏 20、行为 10、执行 10、比较与数据一致性 10 个预设缺陷，另有 13 个正常对照。此次检测命中 50 个，漏报和误报均为零。此处使用同一套已知规则构造样例和检查，样例并非独立外部数据。时间截断是抽查，不能证明没有任何未来泄漏。
