# VeriArbor 实验 001 续行报告：模型输出异常、效果对账与完整恢复体系

日期：2026-11-24
执行者：OpenCode（工程管理/体系修改/证据审查）；业务实现：真实 DeepSeek（未新增真实调用）
范围：本轮**零付费**——错误重放、异常生命周期检查、体系修改、完整离线复验

---

## 0. 一句话结论

精确定位了两处模型输出异常（均为模型协议输出缺陷，非体系缺陷），确认了
goal-driven 流程在「BLOCKED + UNKNOWN」节点上的恢复边界缺口，并以协调方式完善了
既有 `recover_interrupted` 恢复机制（新增文件型叶子的 NOT_APPLIED 对账），使原 Run
在不修改历史、不释放 UNKNOWN、不重置账本的前提下恢复可继续资格。

---

## 1. 九步标准流程矩阵

| 阶段 | 状态 | 说明 |
|---|---|---|
| 1 配置与 Preflight | PASS | 冻结验收/配置不变，preflight 有效 |
| 2 授权/预算/路由 | PASS | 阶段授权仍有效（窗口未过期，剩余 1715 秒） |
| 3 Gateway 真实请求 | PASS | 已真实派发（上一轮 6 次）；本轮无新派发 |
| 4 Planner 提案准入 | PASS | 已准入 `project.persona-memory-engine@1` |
| 5 Worker 业务产物 | PARTIAL | memory_engine.py 正确；README/example 未交付 |
| 6 独立验收 | NOT_RUN | 交付不完整，未进入 checker |
| 7 蛀虫反馈 | PASS | 失败进入下一决策，Planner 中文修复 |
| 8 修复/Resume | 已具备资格 | 本轮完成恢复体系修复；实际 Resume 待批准 |
| 9 隔离度 | 已测量 | miss=0、spill=0（详见 §9） |

---

## 2. 两次 JSON 错误的原始证据与责任归因

### 调用一（2b35f28，schema_validation_failed，FAILED，outcome_unknown=false）

- 原始 `raw_text`（已用 `repr` 逐字节核对）是**合法 JSON**（换行均正确转义为 `\n`），
  `json.loads` 成功，`finish_reason=stop`，`usage` 已知。
- 真实原因：模型在 `write_file` 动作中**多写了字段 `content_sha256: "placeholder"`**：

```json
{"action":"write_file","path":"README.md","content":"...","content_sha256":"placeholder"}
```

  而 `WORKER_SCHEMA` 的 `write_file` 动作 `additionalProperties: false`，只允许
  `action/path/content`。模型混淆了 `read_file` 的**返回**（含 `sha256`/`content_sha256`）
  与 `write_file` 的**输入**，杜撰了字段，且用占位值 `"placeholder"`。
- **归因**：模型协议输出错误（杜撰字段）。Host 的严格 schema 校验**正确拒绝**。

### 调用二（3cf16577，invalid_response，INTERRUPTED_UNKNOWN，outcome_unknown=true）

- `completed_response` 为空，错误 `Invalid control character at line 1 column 376`。
- 真实原因：模型在 JSON 字符串值中输出了**未转义的控制字符**（字面换行），导致流式
  文本无法被 `json.loads` 解析；流在 376 字节处中断，用量未可靠记录。
- **归因**：模型协议输出错误（未转义控制字符）。分类为 UNKNOWN 是**保守且正确**的
  （Provider 已派发、实际用量未知、本地动作未应用）。

**共同点**：均为模型 JSON 输出缺陷，不是 Provider 传输、Gateway 组装或 Host 二次转义
问题（已逐层核对原始字节，无 Host 侧编解码问题）。**未添加宽松 JSON parser，未自动
猜测/修复/执行未验证输出，未静默修改原始响应。**

> 仅两个样本，不据此认定 deepseek-flash 存在普遍性缺陷：该模型在第 1 轮曾正确输出
> memory_engine.py 的完整合法 JSON。

---

## 3. 完整异常生命周期矩阵

| 事实 | 权威 | 调用一 | 调用二 |
|---|---|---|---|
| Provider 已提交 | 账本 provider_calls + error.json | 是 | 是（派发后中断） |
| Provider 可靠终态 | finish_reason / completed_response | 是（stop） | 否 |
| 实际用量已知 | usage | 是（9967/2298） | 否（TOKEN_USAGE_UNAVAILABLE） |
| 模型响应完整 | raw_text 可解析 | 是（完整 JSON） | 否（控制字符截断） |
| 动作合法 | Worker schema | 否（杜撰字段） | 未解析 |
| Permit 已签发 | ExecutionAuthority | 是 | 是 |
| 本地效果发生 | 候选暂存 + publication intent | 否（未提交） | 否（候选暂存为空） |
| Receipt 产生 | attempts/ + node_results/ | 否（FAILED） | 否（BLOCKED） |
| 业务证据适用 | Evidence/GoalAcceptance | N/A | N/A |
| 可合法恢复 | 效果对账 | 是（FAILED 可重试） | 是（NOT_APPLIED 后） |

结论：体系正确区分了「Provider UNKNOWN」与「本地效果未应用」两件事，仅缺一个把
「本地效果未应用」显式记录为 NOT_APPLIED 的恢复入口（见 §4）。

---

## 4. 共同根因与协调修改

### 根因

goal-driven 流程的 `DAGRunner` 未注册 reconciliation executor，而 `recover_interrupted`
只处理 RUNNING/PENDING（进程死亡）与 BLOCKED-cancelled-commit 两类节点；对「Worker
因 GatewayCompletionError 返回 BLOCKED + outcome_unknown」的节点（本地效果可证明
NOT applied）无对账路径，导致 `_unresolved_execution_nodes` 永久阻断规划。

### 协调修改（单一职责，不新增第二套机制）

`cgkn/runtime/dag_runner.py`：

- `recover_interrupted` 增加 `elif record.status == "BLOCKED"` 分支，调用新增的
  `_recover_blocked_unknown`。
- 新增 `_recover_blocked_unknown`：仅对**文件型叶子**（`leaf_contract.effect_domains`
  含 `filesystem`）且 `outcome_unknown=true` 且**候选暂存为空、无 publication intent**
  的节点，追加一条 `VERIFIED_NOT_APPLIED` 对账 Receipt（`outcome_unknown=false`），
  并发出 `EFFECT_RECONCILED` 事件。
- **保留**：原 attempt 字节不变；上游 INTERRUPTED_UNKNOWN 账本记录不清零、不释放
  预留、不结算成本；子进程/观察型叶子（`goal.acceptance@1` 等）仍走各自对账权威。

### 为什么不注册 reconciliation executor

现有 `reconcile_effects` 需要「可信对账执行器」产出 `effect_reconciliation`，但
goal-driven 流程的 `local.file@1` 无此能力，且不存在具备真实效果对账能力的执行器。
按 §四「不注册不具备真实对账能力的执行器」，改为复用既有 `recover_interrupted` 路径，
以「候选暂存为空」这一**真实证据**判定 NOT_APPLIED。

---

## 5. 实际效果对账结果（对原 Run 的离线重放）

对原实验 Run 的字节级副本执行 `recover_interrupted`（离线，无派发）：

- 对账前：`work-49accd5a23fdbd527267` 最新 `attempt-0002`，BLOCKED，`outcome_unknown=true`。
- 对账后：最新 `attempt-0003`，BLOCKED，`outcome_unknown=false`；
  `metadata.reconciliation = {disposition: NOT_APPLIED, source_receipt_hash: aff64084..., original_attempt_id: attempt-0002}`；
  发出 `EFFECT_RECONCILED` 事件；
  原 `attempt-0002` 的 `outcome_unknown=true` **保留不变**。

即：本地效果「未应用」已由真实证据（空候选暂存）确认，节点恢复可继续资格。

---

## 6. 原 UNKNOWN 保留情况

- 账本 `unknown_calls=1`（INTERRUPTED_UNKNOWN，`TOKEN_USAGE_UNAVAILABLE`），**未清除**。
- 原 `attempt-0002` Receipt 的 `outcome_unknown=true` **未改写**。
- 无任何「释放 UNKNOWN」「重置累计用量」「覆盖旧授权」操作。

---

## 7. 原 Run 当前恢复资格

| 项 | 状态 |
|---|---|
| 剩余有效授权 | 6 次调用 / 220120 输入 / 17187 输出 / ¥4.70 |
| 执行窗口 | 未过期（剩余约 1715 秒，60 分钟窗口） |
| 当前候选业务文件 | `attempt-0001/memory_engine.py` 已独立验证 8/8 行为正确，**保留可复用** |
| 文件效果 | workspace 仅含种子工件，无半成品落盘 |
| Permit/Receipt | 原 FAILED/BLOCKED 记录保留 |
| 目标缺口 | R-MEM-08（README/example 交付）未满足 |
| 恢复资格 | **具备**：经 NOT_APPLIED 对账后，Planner 可对未满足要求选择局部合法方法（如 patch/分段写入），无需重生成 memory_engine.py |

> 候选 memory_engine.py 不脱离正式提交机制直接宣布为最终交付；须经正式提交+验收。

---

## 8. 完整离线复验

新增/回归测试（`tests/runtime/test_blocked_unknown_recovery.py`，3 项全过）：

- 文件型 BLOCKED+UNKNOWN、候选暂存为空 → 对账为 NOT_APPLIED，原 attempt 保留。
- 非文件型（`local_process`）→ 不越权对账，保持 UNKNOWN。
- 候选暂存非空（部分效果）→ 保持 UNKNOWN。

既有回归（21 项全过）：`test_cancelled_commit_recovery`、`test_publication_recovery`、
`test_generation_effect_reconciliation`、`test_effect_reconciled_request`、
`test_sunlight_foundation::test_r5...`。完整异常矩阵（A–F）对应关系：

| 场景 | 对应 |
|---|---|
| A 完整终态+可靠用量+非法 JSON | 调用一（schema_validation_failed）→ FAILED |
| B 无终态+不完整响应 | 调用二（invalid_response）→ UNKNOWN |
| C Provider 未知+本地未应用有证据 | 本修复（NOT_APPLIED） |
| D 已提交+中断 | `_recover_cancelled_commit`（既有） |
| E 本地效果无法确认 | 候选暂存非空 → 保持 UNKNOWN |
| F 无关成果与失败共存 | memory_engine.py 候选保留 |

---

## 9. 实际运行隔离度

对「对账 BLOCKED 节点」这一变更（评价范围冻结在变更前）：

- E(c) = {work-49accd5a23fdbd527267}；A(c) = {work-49accd5a23fdbd527267}。
- MissRate=0、SpillRate=0、CrossTalkRate=0、RestartRate=N/A（无重启）、
  IsolationScore=N/A（因 restart 项无观测）、safety_pass=true。
- `__host_planning_root__` 锚点与 `attempt-0001` 候选（memory_engine.py）均未触碰；
  对账不重生成无关成果、不重新规划、不重新执行已完成效果。

自由度观察：现有 Worker 协议已允许 `patch_file`/分段写入等合法替代（§8 已确认
`patch_file` 在 scoped schema 中）；失败后 Agent 有局部修复空间，无新增自主度等级。

---

## 10. 剩余业务目标

- R-MEM-01..07 的核心行为：候选 `memory_engine.py` 已满足（独立验证）。
- **R-MEM-08 交付缺口**：README.md 与 example.py 未正式提交（README 写入失败，
  example.py 已生成但未随 README 提交）。
- 恢复后需：对 `memory_engine.py` 做正式提交+独立验收，并补 README.md（局部方法）。

---

## 11. 后续真实调用所需资源（待批准，不自动续期）

- 模型：deepseek-flash（同前）。
- 授权内剩余：6 次调用、220120 输入、17187 输出、¥4.70、窗口剩余约 28.6 分钟。
- 预计：1 次 Planner（对账后继续）+ Worker 局部写入 README/example（patch/小分段，
  每轮输出受限）+ 1 次 goal.acceptance 观察 ≈ 3–5 次调用，在当前剩余授权内。
- **不申请新预算**；不重开项目；不自动派发。

---

## 12. 合规确认

- 本轮零付费；未触达 Provider；未修改账本（除上一轮已授权登记）；未清除 UNKNOWN；
  未覆盖旧授权；未重置累计预算；未 commit/push。
- 生产源码改动仅两处（协调，非补丁）：
  1. `dag_runner.py` 的 `recover_interrupted` + 新增 `_recover_blocked_unknown`；
  2. 上一轮已完成的系统提示中文化（Planner/Worker 提示，机器协议保留）。
- 未删除历史，未用源码审查代替运行验证，未用候选代码通过 Checker 冒充正式交付。

---

## 结论

1. 两次失败均为**模型协议输出缺陷**（杜撰字段 / 未转义控制字符），体系严格校验正确。
2. 发现并协调修复了 goal-driven 恢复边界缺口：文件型 BLOCKED+UNKNOWN 节点现可经
   真实证据对账为 NOT_APPLIED 而恢复，且不越权触碰子进程/观察型节点。
3. 原 Run 具备合法恢复资格，核心 `memory_engine.py` 候选已独立验证正确、可复用。
4. 完整异常矩阵 A–F 与隔离度（miss=0、spill=0）已离线复验。
5. 后续继续实验的准确资源已核算，等待明确批准后沿九步流程恢复执行。
