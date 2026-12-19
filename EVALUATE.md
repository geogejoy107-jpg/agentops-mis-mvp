# MIS 复测入口

这是供比较的开发快照，未发布为正式版本。代码基于本地候选 8d10b102，保留测试需要的历史依赖，去掉了包含个人路径的输入记录，沿用主线的私有主机发布流程和孵化实验流程。旧报告里的提交号和验收状态只适用于当时的版本。

## 在干净目录复跑

使用 Python 3.14、Git 和 OpenSSL。保留完整 Git 历史，测试会从相邻工作树读取两个固定版本。下列命令只跑本地测试，无需模型密钥。请先查看 [许可](LICENSE) 和 [第三方说明](docs/THIRD_PARTY_NOTICES.md)。

```bash
git clone --single-branch -b codex/public-mis-evaluation https://github.com/geogejoy107-jpg/agentops-mis-mvp.git mis-eval
cd mis-eval
git rev-parse HEAD
git worktree add --detach ../agentops-mis-template-platform-runtime fc7882adad2fae96309df70b7db66c7384abaa53
python3.14 -m venv ../mis-eval-venv
. ../mis-eval-venv/bin/activate
python -m pip install jsonschema==4.26.0
export PYTHONDONTWRITEBYTECODE=1 PYTHONHASHSEED=0 TZ=UTC AGENTOPS_DEPLOYMENT_MODE=local
python -m unittest discover -s tests/template_runtime
python -m unittest discover -s tests/templates/research_lab -t .
python -m unittest tests.agentops_mis_cli.test_template_research_cli
python -m unittest discover -s tests/templates/career_sim -t .
AGENTOPS_C0_TEMPLATE_RUNTIME_REPOSITORY="$(cd ../agentops-mis-template-platform-runtime && pwd)" python -m unittest discover -s tests/templates/quant_research -t .
```

前端可在 ui/start-building-app 下执行 `npm ci --ignore-scripts && npm run build`。这些检查覆盖软件行为，无法证明真人审核提速、线上运行安全或真实交易收益。已知限制见[缺陷表](docs/templates/platform/DEFECT_LEDGER_V1.md)。

## 判断人审是否值得

建议先在可重置的沙箱内做配对试验。选真实业务中反复出现的只读检索、可回滚修改和高风险写入任务，使用脱敏副本。实验前固定任务、通过条件、允许的副作用、模型版本、工具、预算、种子和超时。把超时、拒绝和未启动任务计入分母。每个任务至少跑三轮，随机轮换顺序。所有外部写入都由沙箱替身接收。

| 组别 | 比较目的 |
| --- | --- |
| 原生运行时，保留默认保护 | 测实际替代方案的成本与结果 |
| MIS 记录证据，低风险动作按预设策略放行，高风险仍需人审 | 测运行记录和按风险审批的增量 |
| MIS 当前完整流程 | 在模型、记录和工具相同的条件下测额外审批的代价 |

中间组是建议实验条件，需先核实策略能否配置。无法分组时只报告系统差异，不能归因于审批。真人审核和模拟审批分开统计。高风险运行必须遵守原有审批要求。

逐次记录以下字段。使用匿名编号，保留汇总数据，排除原始输入、输出和凭据。

```csv
task_id,risk,arm,seed,success,unsafe_write,false_block,review_count,human_active_seconds,approval_wait_seconds,elapsed_seconds,cost_usd,receipt_complete
```

按风险层分别报告任务成功率、越权写入率、合法任务误拦率、每任务审批次数、人工操作分钟数、等待时间中位数和 P95、总成本除以成功任务数。人工操作和排队时间分开计时。对同一任务做配对差，按任务聚类抽样计算置信区间。若基线从未发生越权写入，该样本无法证明风险下降。只有在任务质量可接受且节省人力或降低实际错误损失时，才有理由扩大使用。

另见 [MIS 现有指标](docs/evaluation/EVALUATION_SCORECARD_V0.md) 和 [M1 独立基准](https://github.com/geogejoy107-jpg/researchops-skill-trace-fabric/tree/c2355a96aeada6be4a90bad08b9deb49f264a4d7/benchmarks/researchops_m1)。M1 的模拟审批不提供 MIS 真人审核耗时数据。
