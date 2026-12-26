# YINCE 持续集成

[工作流](../.github/workflows/yince.yml) 由推送、拉取请求或手动触发。GitHub Actions 在 Ubuntu 上分别运行 Python 3.11 与 3.13，使用不同的 NumPy 和 pandas 版本。仓库权限只读，不发布网站，不更新模拟交易账本，不上传历史行情、账户信息或本地模型。每个任务仅上传本次合成实验的摘要，保留三天，供后续任务交叉核对。

依赖安装和 GitHub 任务调度需要网络。实验使用三个本地生成的合成价格序列。测试会禁止快速实验访问网络，Agent 使用可复现的测试模型和仓库样例，前向模块使用隔离的时钟、行情与临时数据库。

## 本地复现

以下命令从仓库根目录运行。Python 环境应已满足项目开发依赖，前端使用 Node.js 24 和锁文件。首次构建需先执行 `npm --prefix frontend ci`。

```powershell
npm --prefix frontend run build
$env:YINCE_TEST_DIST = (Resolve-Path frontend/dist).Path
$checks = (Get-ChildItem -Path tests/test_yince_*.py).FullName
.\.venv\Scripts\python.exe -m pytest -q -o 'addopts=' -p no:cacheprovider $checks tests/test_composite_cn_a.py tests/test_cn_a_factor_panel.py tests/test_composite_advisory_cn_a.py tests/test_web_api_service.py tests/test_api_research_presentation.py
.\.venv\Scripts\python.exe -m yince benchmark --preset quick
.\.venv\Scripts\python.exe -m yince verify model-test/outputs/yince/quick/summary.json
```

缺少 `YINCE_TEST_DIST` 时，本地只跳过实际构建产物的服务测试。CI 的两个任务都设置此变量，要求 FastAPI 能返回实验室页面与页面引用的带哈希资源，并检查打包后的前端包含研究路由和接口地址。接口测试向应用直接发起 ASGI 请求，覆盖只读查询、损坏文件隔离和内部元数据过滤。页面外观和交互仍需浏览器验收。

## 校验口径

固定合成样例包含 3 只模拟股票、3 段各 63 个交易区间、567 个股票日。每段从现金起步，下一次有报价的开盘执行，最后一次开盘平仓。每次单边换仓计费 3 bps。每个交易区间取三只股票的等权平均净收益，再以复利计算净值。

| 模型 | 累计净收益 | 最大回撤 | 累计换手 |
|---|---:|---:|---:|
| 满仓持有 | 0.3089% | -16.1972% | 6.0000 |
| 固定半仓 | 0.3741% | -8.4069% | 3.0000 |
| 波动率目标 | 1.1316% | -8.3069% | 6.7249 |
| 动量 | 8.8035% | -5.1014% | 18.6667 |
| 反转 | 3.1199% | -11.4906% | 38.0000 |

这些数字只用于软件回归。在 [SDK 测试](../tests/test_yince_sdk.py) 中用更高精度核对，绝对误差阈值为 1e-9。对满仓和半仓另行从原始开盘价格重建全部 189 个日收益，独立检查交易方向和首末费用。一个可手算的短样例另测缺失开盘、换仓费用和末次平仓。

同一依赖环境内重复运行两次，核对指纹、文件摘要与报告。篡改代码版本、运行库版本、汇总数值、产物清单、日收益文件或 HTML 报告的测试必须失败。跨环境时，任务按日期、折、资格、检查结果、模型指标和整条净值路径逐项比较。运行时间、库版本、压缩文件和 CSV 序列化摘要可能因环境不同而变化，这些字段不要求跨环境逐字一致。

回归失败时先检查首个差异对应的交易日、有效仓位、费用和收益。若实验协议有意改变，在代码审查中说明具体变更及影响，重新核对独立的计算样例，再更新基准和本页。私有冻结数据、完整 LSTM 研究和真实本地大模型推理需在相应运行环境中另行验证。
