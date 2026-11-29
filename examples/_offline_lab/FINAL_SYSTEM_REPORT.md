# VeriArbor 完整体系最终验收报告（跨进程执行连续性验证）

日期：2026-11-24
执行者：OpenCode（工作区 `D:\VeriArbor_`；canonical Core `D:/VeriArbor`；Host `F:/CGKN-LeanLoop-V1-20261101`；Gateway `D:/cgkn-provider-api-lab`）
范围：离线确定性实验（本地 loopback Gateway + 脚本化 Planner/Worker 响应）。**零次真实付费 Provider 调用。**

本轮在上一轮（正常执行、能力冷启动、错误反馈、局部修复、运行隔离）基础上，完成**跨进程执行连续性**与**必要安全边界**的验证，并复验完整九步体系。

---

## A. 执行连续性生命周期（本轮核心）

按完整生命周期检查并实测：

| 生命周期环节 | 唯一权威 | 实测证据 |
|---|---|---|
| 初始授权 | `test-authorization.json`（离线授权） | Phase1 读取，`max_planning_decisions=2` |
| 执行段 | 冻结 `goal-config.json` + 账本 | 2 个决策（构建 + 观察） |
| 请求预留 | 账本 `budget.json` | 每次派发前预留 |
| 正式提交 | `events.jsonl` + `attempts/` | NODE_DISPATCHED/FINISHED |
| 安全检查点 | `PlanningDecisionBound` | 决策段用尽，`escalation_reason="agent decision limit reached"` |
| 进程停止 | `SESSION_OWNER_STARTED` → 进程退出 | Phase1 退出码 3 |
| 授权段结束 | `PlanningDecisionBound` | 同上 |
| 后继授权 | `resource-revision.json`（`VeriArborResourceRevision`） | `revise` 命令，`before_mpd=2 → after_mpd=8` |
| Resume | `AGENT_CHECKPOINT_RECOVERED` | Phase3 恢复同一 Run，`automatic_replay=false` |
| 后续执行 | 修复（`update_config` + `retry_node`） | `SUBGRAPH_INVALIDATED {summary,observe-root}` |
| 最终独立验收 | `goal_acceptance.json` | `observe-root attempt-0002 = VERIFIED` |

**不可变历史**：`goal-config.json`（初始）、`goal-config-revisions/<identity>.json`（后继修订）、`events.jsonl`、`attempts/`、`resource-revision.json`。
**合法修订**：通过 `revise` 登记 `requirement_revision` + `resource_authorization`，仅 `resource_and_effect_limits.max_planning_decisions` 非递减。

### 三个实际进程的身份与连续性

| 进程 | 命令 | 退出码 | 事件时间(UTC) | 实际动作 |
|---|---|---|---|---|
| P1 | `start` | 3 | 11:57:23 `SESSION_OWNER_STARTED`；11:57:24 `RUN_CREATED`(clock_pid=36052) | 构建→观察→`FAILED`→决策界停 |
| P2 | `revise` | 0 | 11:57:30 `GOAL_CONFIG_CHANGE_REGISTERED`+`GOAL_CONFIG_REVISED` | 登记后继资源修订授权 |
| P3 | `resume` | 0 | 11:57:31 `SESSION_OWNER_STARTED`+`AGENT_CHECKPOINT_RECOVERED` | 修复→下游失效重验→`VERIFIED` |

同一 `run_id=continuous-one`，事件流连续（`events.jsonl` 完整）。账本累计 `api_calls=8`（P1 的 6 次 + P3 的 2 次），**未重置**。

### 后继授权正确性（§4）

- `resource-revision.json`：`kind=VeriArborResourceRevision, status=AUTHORIZED, before_mpd=2, after_mpd=8`，`parent_config_identity` 绑定旧配置，`before_limits`/`after_limits` 精确绑定，`ledger_sha256` 绑定当前账本。
- 旧授权 `test-authorization.json` **未改**（`offline-test-authorization` 原文保留）。
- 旧授权 Hash **未改**（不冒充旧身份）。
- 累计使用量 **未重置**（8 次调用完整保留）。
- **未释放 UNKNOWN**（本次无 UNKNOWN，`unknown_calls=0`）。
- 新授权存于独立 `resource-revision.json` + `goal-config-revisions/` 不可变文件，**未覆盖**旧文件。
- 后继授权只作用于隔离测试环境（loopback），**不获得真实远端 Provider 权限**。

---

## B. EventStore 边界（正反例，`verify_boundaries.py` 10/10）

| 用例 | 预期 | 结果 |
|---|---|---|
| 全新 Run 无事件日志 | 正常初始化为空 `()` | PASS |
| 事件日志损坏 | `StateStoreError` 拒绝 | PASS |
| 已有历史（run_state.json）但日志丢失 | 识别为「历史丢失」，拒绝恢复 | PASS |
| 已有历史（decision-*.json）但日志丢失 | 识别为「历史丢失」，拒绝恢复 | PASS |
| 全新 Run 不被误判为历史 | 识别为 FRESH_RUN | PASS |

关键实现位于 `project_loop.py:424-429`：`events.jsonl` 存在→加载；缺失但 `run_state.json`/`decision-*.json` 存在→`StateStoreError('existing execution history has no event log; reconcile evidence before continuation')`；否则才是新 Run。**已正确区分三类，无需修改。**

---

## C. 离线派发安全（负例，`verify_boundaries.py`）

| 用例 | 预期 | 结果 |
|---|---|---|
| 非 loopback Gateway URL（含 https 真实端点/带凭据/带查询） | `_loopback_base_url` 拒绝 | PASS |
| 无 Gateway 且无应用 profile | 不落入 legacy 客户端（`no legacy fallback`） | PASS |
| 非本地 HTTP `base_url` | `ProviderConfig` 拒绝（`ConfigurationError`） | PASS |
| 路由 `fallback != deny` | 拒绝（`automatic Provider fallback is forbidden`） | PASS |
| 未授权模型候选 | `ModelEscalationDenied`（含 `MODEL_NOT_AUTHORIZED`） | PASS |

验证了 endpoint/fallback/重定向（`follow_redirects=False`）/凭据（`secret_backend='none'`）在**实际网络派发之前**被拒绝；测试账本与测试模型经验与生产隔离。**未发送任何真实远端请求。**

---

## D. 运行隔离度收口（跨进程）

静态（canonical Core）：30 模块、45 依赖边、0 循环、平均 blast radius **1.97**。

运行时（真实事件轨迹，`veriarbor.isolation.compute_isolation`）：

| 变更 | MissRate | SpillRate | CrossTalkRate | RestartRate | IsolationScore | safety_pass |
|---|---|---|---|---|---|---|
| 修复 summary（连续，Port 不变） | 0 | 0 | 0 | 0 | 100 | true |
| 新增 observe-root | 0 | 0 | 0 | N/A | N/A | true |
| **跨进程修复 summary** | 0 | 0 | 0 | 0 | 100 | true |
| **后继资源修订授权** | N/A | 0 | 0 | N/A | N/A | true |

关键性质（跨进程）：修复仅 `SUBGRAPH_INVALIDATED {summary, observe-root}`；无关锚点 `host.project-agent@1` 不重执行；`revise` 授权本身派发 0 节点。跨进程 resume 是 1 次必要重启，非不必要重启。无漏失效、无过度失效、无不必要交接。

**未用静态 blast radius 冒充运行隔离度**；未把少量场景扩大解释为全系统完美隔离（N/A 项明确标注）。

---

## E. 自由度与重新驱动（§8）

沿错误修复 + 跨进程恢复轨迹观察：

- 合法替代方法：修复走 `update_config + retry_node`（局部修复，非全局重规划），合法可用。
- 保留有效成果：首次已正确的 `PROJECT.md/AGENTS.md/example-output.json` 未在修复中重复生成（重试仅重写 `main.py`）。
- 无机械限制：未发现无依据的静态限制压缩行动空间。
- 无重复失败：修复前已观察到 `FAILED`，修复为「负分钟过滤」的具体新方法，非重复原方法。
- 人工介入：跨进程 resume 的 `revise` 是算子授权的后继段登记（必要），非不必要的 ASK_USER。
- 反馈持续适用：`FAILED`（`goal_evidence.failed=['root']`）在 resume 新进程中仍作为有效反馈进入修复决策上下文。

**诚实声明**：替代方案由确定性 fixture 提供，只证明体系能接收反馈、接受合法动作并完成修复，不证明真实模型自主选择与动力（留待真实实验）。

---

## F. 九步验收矩阵（最终）

| 阶段 | 状态 | 通过条件 | 实际证据 | 尚未验证范围 |
|---|---|---|---|---|
| 1 配置与 Preflight | PASS | 导入正确、测试通过、无循环 | Core 101 测试通过、0 循环、离线 run 启动 | 生产网络环境 |
| 2 授权/预算/路由 | PASS | 合法派发、非法拒绝、预算一致 | 离线账本+路由+预算上限生效 | 真实计费 |
| 3 Gateway 接收请求 | PASS | 请求可传输、异常可分类 | loopback Gateway 收发 Planner/Worker | 真实上游 |
| 4 Planner 提案准入 | PASS | 合法提案编译准入、非法拒绝 | add_node→leaf_contract→准入一次通过 | 真实模型提案 |
| 5 Worker 业务产物 | PASS | 真实文件、可执行 | main.py 等 4 文件，独立程序输出正确 | 真实模型生成 |
| 6 独立验收 | PASS | 接受合法、拒绝错误、证据绑定 | checker FAILED→VERIFIED（A/B） | — |
| 7 蛀虫反馈 | PASS | 失败进入反馈、可被决策消费 | `goal_evidence.failed=['root']` 进入下一决策 | 真实模型自主 |
| 8 修复/Resume/验收 | PASS | 停止后恢复、局部修复、不重复无关成果 | 跨进程 resume（P1→P2→P3）+ VERIFIED | 真实模型修复 |
| 9 运行隔离度 | PASS(已测量) | 相关失效、无关保留、可计算 | miss=0/spill=0、静态 1.97 | 更大规模 |

**两条完整轨迹保留**：
- A：正常任务（`runs/iso`）→ 6 次调用 → SUCCEEDED。
- B：受控失败 + 跨进程恢复（`runs/iso-resume`）→ FAILED → 决策界停 → 后继授权 → 修复 → VERIFIED。

---

## G. 剩余问题（如实）

1. **历史约 20 秒 Gateway 断连**：本地 loopback 未复现，仍作为已知未决问题保留（不要求为寻找该故障无限延长本轮）。
2. **真实模型自主能力**：零次真实 Provider 调用，不作为离线工程验收失败项；留待下一轮真实实验。
3. 无需要修改生产源码的系统缺陷——本轮未改动 Core/Host/Gateway 任何生产源码。

---

## H. 下一轮真实 DeepSeek 实验资源草案（未登记，不产生付费）

- **任务**：领域无关、可确定性验收的小型软件任务（如 CSV 分组汇总 CLI），不涉及媒体。
- **语言**：Planner 与 Worker 的 System Prompt、用户任务、目标契约自然语言、能力描述、蛀虫反馈、修复要求、验收说明均使用**中文**；Schema 字段/枚举/代码/路径保持原格式。
- **模型**：DeepSeek 低成本 chat 模型（具体型号待用户批准后按当前费率选择）；Planner 与 Worker 同型号时为 SELF_CRITIQUE，非跨模型验收。
- **调用**：Planner 1–2 轮 + Worker 3–5 轮 + Checker/修复若干。
- **每轮上限**：input ≤ 8k token、output ≤ 2k token（不用此前被证明不足的「2 次调用/8000 输出」模式）。
- **总 Token/费用**：按当前费率与真实请求大小计算；首轮控制在数元人民币量级；每次请求计入授权。
- **执行窗口**：一次受控运行，UNKNOWN 保守预留，超时/预算耗尽/独立验收失败即停止并保留证据。
- **独立验收**：冻结 Checker 与 GoalAcceptance，模型不得自评成功。
- **评价方法**：隔离度（E(c)/A(c) + MissRate/SpillRate/CrossTalkRate/RestartRate）、自由度（合法替代动作是否可执行、有无无依据限制）、反馈与恢复（失败→反馈→替代→修复→Resume→验收闭环）。
- **停止条件**：UNKNOWN 不清零、预算耗尽、独立验收失败；不修改生产账本、不清除历史 UNKNOWN、不删除正式证据、不 commit/push。

---

## 结论

1. 跨进程执行连续性闭环成立：`start → FAILED → PlanningDecisionBound 安全检查点 → 进程停止 → 后继资源修订授权(revise) → resume 同一 Run → 局部修复 → 独立验收 VERIFIED`，同一 Run、同一账本、同一事件流。
2. 后继授权正确：旧授权未改、Hash 未改、累计用量未重置、UNKNOWN 未释放、独立不可变修订文件。
3. EventStore 边界（正反例）与离线派发安全（负例）各 10/10 通过，无生产源码缺陷。
4. 九步流程完整可运行、可恢复、可独立验收、隔离度可测量（miss=0、spill=0）。
5. 基础架构重构结束条件满足：正常离线交付、错误反馈闭环、跨进程 Resume、后继授权合法、离线派发安全、EventStore 恢复安全、隔离度实测、已有成果保留、无新增重复职责或旁路。
