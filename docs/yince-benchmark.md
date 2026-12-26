# 双市场实验协议

这次研究比较固定策略在同一批市场数据上的表现。复核时已经可以看到过去的试验结果，以下窗口均为历史评估。标的从旧项目冻结池中取得，存在选样、幸存者和前复权历史修订偏差。

## 从现有环境复现

在仓库根目录使用项目虚拟环境。快速实验依赖现有 NumPy、pandas、scikit-learn，运行时不联网。完整实验还使用 LightGBM 与 CPU 版 PyTorch，依赖已列于 `requirements-research.txt`。

```bash
python -m yince benchmark --preset quick
python -m yince verify model-test/outputs/yince/quick/summary.json
python -m yince benchmark --preset full
python -m yince verify model-test/outputs/yince/full/summary.json
python -m yince.robustness
```

完整实验需要 `model-test/outputs/full_us_deans_60` 和 `full_cn_a_deans_60` 下的 `data_manifest.json` 与 `data_snapshot/`。缺少任一输入会停止。原始行情及大体积输出没有提交到 Git。其他位置的同一快照可用 `--source` 指定共同父目录，验证时同样传入。每次运行保留独立 UTC 目录。每个市场有逐日压缩 CSV、逐标的指标 CSV，另外有实验摘要和 HTML 报告。目录外的 summary.json 指向最后一次完整运行。验证会比对本机代码、依赖、原始输入、文件清单和摘要，重建报告。哈希用于发现意外改动，不能认证来源。

## 协议

1. 逐个核对两市场原始 CSV 与清单的标的、市场、摘要。在各市场交易日并集的末 1,260 个日期内，止于全池最早的快照结束日。A 股止于 2026-08-14，美股止于 2026-08-07。快速实验以固定种子生成 3 条 630 个工作日的模拟价格路径，运行 5 个对照和 3 个 63 日窗口。
2. 全量实验逐市场独立拟合。四个连续的 126 日窗口共享相邻边界的开盘价，各自从现金开始并在末端清仓，收益区间不重叠。训练期逐折扩展，后接 20 日隔离、63 日验证和模型比较。验证期供自适应模型积累历史反馈，不做参数搜索，各方法调参预算均为 0。标签在训练数据截断后逐股计算，从下一次开盘到其后第 5 次开盘，剔除不完整标签和开头的 120 行。
3. 入选要求截断前至少 400 条记录，窗口开始前检查开高低收一致性、零量和超 50% 的开盘或收盘变化。先确定资格，遇合格股票末端无开盘或覆盖不足时中止该轮。美股排除 RUBI、MA、COF、WFC、NVO、CAT。HON 在最后一折出现异常跳变，已单列剔除敏感性。A 股 60 只均纳入。各组统一使用相同的股票和日期。
4. 对照组包括满仓、半仓、12% 年化目标波动率、20 日动量和 5 日反转。SM 复用原始十因子规则，FSM 的因子分析仅拟合训练集，收敛容差为每样本 0.0001。Ridge、ElasticNet、LightGBM 和 LSTM 共用训练期标准化的十因子和五日预测目标。LSTM 的序列长为 10，隐层宽 12，训练 3 轮。预测以固定 tanh 映射限制在 0 到 1。Adaptive mix 对六个专家的已实现成本后表现做指数加权，最多使用过去 40 条记录，当前信号最多使用截至前两条决策的回报。这是独立研究版本，与历史站点默认路由分开。
5. 收盘后决定目标，下一可观察开盘生效，缺开盘时按上次开盘估值并保持头寸，复牌时一次反映缺口。每次变仓按绝对目标仓位差收取美股 3 bp、A 股 8 bp 的单边费用。首笔费用合入第一个收益区间，末笔计入最后一个。成本敏感性保留基础决策，将费用乘以 2 或 4。未建模涨跌停排队、股数取整、资金容量、税费明细、融资、现金利息与实际成交。
6. 按日对标的净收益取等权平均后复利。此为策略诊断，不包含维持股票间等权的再平衡费用。Sharpe 采用日均值除以样本标准差乘以 √252，零方差按缺失处理，最大回撤从初始净值 1 起算。表中换手和费用为平均日值的跨日加总。窗口内固定暴露另行计数。
7. 每折在中点截断重算各模型输出，对比重叠决策。按原始信号日期重建生效时点，再用独立差分校验换手与收益。图中的 95% 区间使用按日期对齐的 20 日循环分块重采样 1,000 次，估计相对半仓的年化日均差，未校正多重比较。正式复核用 5,000 次分块重采样，另做 10 日和 40 日敏感性。详见[配对统计与风险匹配](yince-robustness.md)。

## 接入自己的策略

策略接收按日期递增的单股 OHLCV 表，返回同索引的一维目标仓位。回调接收完整表用于向量化计算，必须自觉只使用当时可用的信息。截断检查只能覆盖指定的时点，无法证明所有数据都合规。

```python
from yince import Experiment, AuditSuite

def trend(frame):
    return (frame.close > frame.close.rolling(30).mean()).astype(float)

result = Experiment(strategy=trend).run()
print(result.compare_baselines()[["total", "sharpe", "drawdown"]])
review = AuditSuite().evaluate(result)
print(review.show_failures(), review.warnings)
result.export_report("trend.html")
```

不传 data 时使用模拟行情。可以传入以股票代码为键的 pandas DataFrame 字典，表含 date、open、high、low、close、volume，或使用 DatetimeIndex。快速路径至少需要 489 个交易日。失败时优先查看错误、覆盖与静态仓位警告。自定义策略只能在可信本地 Python 环境执行，网页接口只读。
