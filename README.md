# Agent Observability & Eval

这个项目读取 Agent 工作流导出的 JSONL 事件，并给出可自动核对的评测结果。首版支持来自 Workflow Agent Studio 的一笔退款待核实工单。

## 评测规则

1. 三条事件来自同一次运行和同一笔工单，依次是 `draft_created`、`approval_rejected`、`approval_accepted`。
2. 生成草稿后，工单为 `waiting_for_review`。
3. 选择 `confirm_refund` 后，记录 `refund_decision_mismatch`，工单仍为 `waiting_for_review`。
4. 选择 `needs_verification` 后，工单变为 `approved`。

## 本地运行

在项目根目录使用 Python 3.10 或更高版本即可运行。示例文件是模拟工单的运行记录。

```powershell
python evaluate_trace.py .\examples\refund_review_trace.jsonl
$LASTEXITCODE
python evaluate_trace.py .\examples\refund_review_trace_invalid.jsonl
$LASTEXITCODE
```

| 输入 | 预期 |
|---|---|
| `refund_review_trace.jsonl` | `passed: true`，退出码 `0` |
| `refund_review_trace_invalid.jsonl` | `passed: false`，报告拒绝审批后工单状态错误，退出码 `1` |
| 无法读取或解析的文件 | 输出 `input_error`，退出码 `2` |

反例只将拒绝事件的状态改为 `approved`。两个样例的最终事件都显示 `approved`，检查器会核对中间状态和审批结论。


## 订单缺失场景

```powershell
python evaluate_trace.py .\examples\missing_order_trace.jsonl --scenario missing-order
```

该场景要求在可选的订单分流事件之后，只有一次 `order_lookup`，`found` 为 `false`，状态为 `waiting_for_information`。出现草稿或审批事件时，评测失败。默认的退款审批评测也支持在旧版三条事件前附带一次成功的 `order_lookup`。

## 转人工场景

```powershell
python evaluate_trace.py .\examples\manual_review_trace.jsonl --scenario manual-review
```

客服营业时间工单应只记录 `ticket_routed`，路由为 `manual_review`，状态为 `waiting_for_manual_review`。额外的订单查询或草稿事件会让评测失败。


## 验收真实模型分流

从工作台导出订单和转人工的两份 JSONL。将下面的文件路径换成实际导出路径：

```powershell
python .\evaluate_trace.py .\order.jsonl --scenario order-routing --require-model
python .\evaluate_trace.py .\manual.jsonl --scenario manual-review --require-model
```

订单场景要求依次分流、查订单、生成草稿，最后进入 `waiting_for_review`。`--require-model` 会检查分流来源，以及存在草稿事件时的草稿来源。


## 模型用量汇总

输入含 `model_call` 的追踪时，评测结果包含 `model_metrics`。可查看模型调用次数、每次调用的耗时和 Token 数，以及该次运行的模型调用合计。某项用量缺失时，相应的总量为 `null`。耗时合计指模型调用时间，业务评测仍根据分流、查单、草稿和审批事件判断。


## 同一批工单对比分流

`compare_routing.py` 把 [三条带标准答案的工单](examples/routing_comparison_cases.json) 分别交给规则模式和模型模式。每种模式使用自己的临时数据库，复用同一份订单数据和评测逻辑。

在两个项目同级存放时，从本项目目录运行以下命令。模型模式通过工作台读取共用的方舟配置。首次使用时，在工作台运行 `python .\model_config.py setup`。

```powershell
python .\compare_routing.py --mode both --output .\routing-comparison.json
```

可用 `--mode rule` 单独测规则。模型配置缺失时，`both` 仍会输出规则结果，将模型标为 `not_run`，并返回退出码 `2`。完整跑完的评测返回 `0`，每条用例是否通过以 `route_correct` 和 `workflow_passed` 为准。

| 工单 | 标准路由 | 规则版实测 |
|---|---|---|
| C01 · 明确的订单退款问题 | `order_issue` | 通过 |
| C02 · 客服营业时间 | `manual_review` | 通过 |
| C03 · 问包裹到哪儿了 | `order_issue` | 误分到 `manual_review`，没有查单 |

规则版分流正确 2/3，完整流程通过 2/3。报告保留实际路由、执行事件和失败原因。`routing_model` 只统计分流调用，`workflow_model` 汇总分流和写稿的模型调用。真实模型结果以重新运行产生的报告为准。

### 一次真实方舟对照结果

模型为 `kimi-k3-1-pro-261024`，两种模式各运行同一批 3 条模拟工单一次。

| 指标 | 规则版 | 模型版 |
|---|---:|---:|
| 分流正确 | 2/3 | 3/3 |
| 流程通过 | 2/3 | 3/3 |
| 分流模型调用 | 0 次 | 3 次 |
| 分流模型用量 | 0 Token | 754 Token |
| 分流模型耗时合计 | 无模型调用 | 13.282 秒 |
| 分流与写稿合计 | 无模型调用 | 5 次调用，1,952 Token，38.761 秒 |

C03「A101 那个包裹现在到哪儿了？」在规则版被转人工，模型版正确分到 `order_issue`，查单后生成待审批草稿。耗时是模型请求的累计时间。样本规模为 3 条、各运行一次，适合展示这条规则漏判的样例。


## 扩展分流回归集

[回归集](examples/routing_regression_cases.json) 包含 12 条独立样例。`--dataset` 可以切换评测集，省略时使用上面的 3 条样例。每条样例有唯一工单编号、预期路由和流程场景。设置 `category` 后，报告还会按类别统计结果。

```powershell
python .\compare_routing.py --mode rule --dataset .\examples\routing_regression_cases.json --output .\routing-regression-rule.json
```

规则版结果保存在 [回归报告](routing-regression-rule.json)，分流正确和流程通过均为 **7/12**。

| 类别 | 规则版流程通过 | 失败现象 |
|---|---:|---|
| 明确订单问题 | 3/3 | 三条都查单并生成草稿 |
| 隐含物流问题 | 0/3 | 问包裹去向、收货时间时被转人工 |
| 人工咨询 | 2/3 | 应聘退款专员被关键词误分到订单流程 |
| 订单查无记录 | 2/3 | 一条未命中关键词，提前转人工，未执行查单 |

若已完成一次性方舟配置，可把命令中的 `--mode rule` 换成 `--mode both`，并把输出文件改为 `routing-regression-both.json`，以便保留规则基线。


### 12 条回归用例的真实方舟结果

模型为 `doubao-seed-2-1-pro-260915`。规则版和模型版分别跑了同一批 12 条工单。 [完整报告](routing-regression-both.json)

| 类别 | 规则版流程通过 | 模型版流程通过 |
|---|---:|---:|
| 明确订单问题 | 3/3 | 2/3 |
| 隐含物流问题 | 0/3 | 1/3 |
| 人工咨询 | 2/3 | 3/3 |
| 订单查无记录 | 2/3 | 3/3 |
| **合计** | **7/12** | **9/12** |

模型未通过的 `R202`、`R204`、`R205` 都报告方舟请求失败，未留下可评分的实际路由。现有错误信息将连接异常和超时归为一类。9 条返回结果的工单分流均正确，整批仍按 9/12 计分。

报告中的用量合计仅覆盖 9 条返回结果的工单：12 次可统计调用、5,658 Token，模型调用耗时加总约 112.917 秒。三条失败工单的调用用量未纳入该合计。


### 单独复测失败工单

`--case` 可重复使用，用于只执行指定工单。下面的命令复测原报告中方舟请求失败的三个用例，并把结果写入单独的文件。

```powershell
python .\compare_routing.py --mode model --dataset .\examples\routing_regression_cases.json --case R202 --case R204 --case R205 --output .\routing-regression-retry.json
```

如果请求仍失败，逐条结果中的 `error` 会指出发生在 `routing` 或 `drafting`，并标记 `timeout`、`connection_error` 或 `http_error`。HTTP 错误保留状态码。新报告用于排查这三条用例，整批结果仍可从原报告复查。

### 三条失败工单的复测结果

复测 3 条，`R202` 和 `R205` 均进入订单流程并生成待审批草稿。`R204` 已进入写稿阶段，等待方舟响应超时，整条流程判为失败。本次复测通过 2/3。该数字仅描述失败样本的复测，整批首次通过率仍为 9/12。

[复测报告](routing-regression-retry.json)

### 加入写稿重试后的 R204 验收

使用真实方舟模型复测 R204，分流、查单和草稿生成均通过。追踪记录显示本次分流成功一次、写稿成功一次，写稿用时 17.123 秒。真实请求的首次写稿成功，本次未触发重试。模拟故障验证了首次写稿超时后只重试写稿，以及连续两次超时后转人工。

[R204 单条验收报告](routing-r204-retry-verified.json)


## 回归测试

在当前仓库根目录运行以下命令。测试使用 Python 标准库和本地样例。

```powershell
python -B -m unittest discover -s tests -v
```

推送或提交拉取请求时，GitHub Actions 会用 Python 3.12 在 Windows 和 Ubuntu 上运行这些检查。模型调用在测试中用模拟响应，CI 无需配置方舟密钥。
