# VeriArbor 真实 Agent 能力实验 001 报告：Persona Memory Engine

日期：2026-11-24
执行者：OpenCode（工程管理/环境准备/证据审查）；业务实现：真实 DeepSeek（deepseek-flash）
模型：`deepseek-flash`（DeepSeek-V4.1-Flash-1017），Planner/Worker 同模型（SELF_CRITIQUE）
资源：已授权 12 次调用 / 300K 输入 / 32K 输出 / ¥5 硬上限 / 60 分钟窗口

---

## 0. 一句话结论

真实 DeepSeek 在 VeriArbor 体系内**成功自主完成目标理解、能力构筑、实现方法选择，并生成了业务逻辑完全正确**的 `memory_engine.py`；但暴露了一个**系统性、可复现的模型缺陷**——在 `write_file` 动作的 `content` 字段中输出多行 Markdown 时，未转义换行等控制字符，导致非法 JSON（`Invalid control character`），使 README.md 交付失败，且修复重试再次命中同一缺陷，最终以 UNKNOWN 停止。

---

## A. 真实执行轨迹（9 步）

| 步骤 | 状态 | 证据 |
|---|---|---|
| 1 配置与 Preflight | PASS | 冻结 checker/接口/需求；preflight 除授权字段外全部通过 |
| 2 授权/预算/路由 | PASS | `authorize-budget` 登记阶段授权；模型路由 deepseek-flash 证据引用完整 |
| 3 Gateway 接收真实请求 | PASS | 真实 loopback Gateway 派发至 `api.deepseek.com/v1`（keyring 凭据） |
| 4 Planner 提案准入 | PASS | Planner 自主构筑 `project.persona-memory-engine@1`（llm.cheap@1）并准入 |
| 5 Worker 业务产物 | **PARTIAL** | `memory_engine.py` 正确生成；`README.md` 因 JSON 控制字符失败 |
| 6 独立验收 | NOT_RUN | 因 README 失败未进入 checker 验收 |
| 7 蛀虫反馈 | PASS | 失败进入下一决策；Planner 自主提出中文修复要求 |
| 8 修复/Resume | **PARTIAL** | 修复被同一 JSON 缺陷打断 → UNKNOWN → BLOCKED |
| 9 隔离度 | 未测量 | 无已提交修复变更，标记 N/A |

**实际模型调用**：6 次（4 SUCCEEDED + 1 FAILED + 1 INTERRUPTED_UNKNOWN）
**实际消耗**：输入 79,880（保守预留）/ 实际 64,578 token；输出 14,813 / 实际 6,621 token；**费用 ¥0.30**（远低于 ¥5 上限）

---

## B. 真实模型能力证据（核心）

### B.1 自主目标细化（PASS）

Planner 自主产出的 `leaf_goal`（中文，节选）：

> 严格遵循 INTERFACE.md：入口为工作区根目录 memory_engine.py，调用形式
> `python memory_engine.py <命令> '<JSON负载>'`。事实字段 object/attribute/value/source
> 均为非空字符串；同一对象同一属性同一时刻仅一条当前有效事实，历史版本全部保留，
> version 从 1 单调递增。add 新增并返回 version；query 返回 found/facts，不存在返回
> found:false 与空数组，不得虚构；revise 仅对已存在事实生效…… 状态必须真正落盘到
> 当前工作目录…… 保证跨子进程重启后当前事实、历史与来源关联正确……

模型完整复述并内化了全部 8 项需求与冻结接口契约。

### B.2 自主能力构筑与实现方法选择（PASS）

- 能力：`project.persona-memory-engine@1`（`llm.cheap@1`）
- `target_paths = [memory_engine.py, README.md, example.py]`
- `component_roots = [src, tests]`
- 存储：自主选择 CWD 下 `memory_store.json`，原子写入（tempfile + fsync + os.replace）

### B.3 业务代码正确性（PASS，直接运行验证）

我把 Worker 生成（未提交）的 `memory_engine.py` 复制到临时目录，用冻结的独立 checker
直接调用，全部行为正确：

- `add` → `{"version":1,...}` ✓
- `query` 存在 → `found:true, facts[...]`（按 attribute 排序）✓
- `query` 不存在 → `found:false, facts:[]`（不虚构）✓
- `revise` → 新事实成为当前（version 2），旧事实保留历史 ✓
- `history` → 版本从旧到新 ✓
- `sources` → 去重来源 ✓
- `revise` 不存在 → 非零退出 + `{"error":"事实不存在，无法修订:..."}`（不静默创建）✓

即：**核心业务逻辑满足全部 R-MEM-01..08 的行为要求。**

---

## C. 自然业务错误：JSON 控制字符（关键发现）

### C.1 现象

Worker 第一次写入 `README.md`（多行 Markdown，含标题、代码块、表格）时，模型输出的
JSON 中 `content` 字段含**未转义的控制字符**（字面换行），导致：

- 第一次：`schema_validation_failed`（明确 FAILED，`outcome_unknown=False`）
- 修复重试：`invalid_response: Invalid control character at line 1 column 376`（流解析中断，`outcome_unknown=True`）

### C.2 根因

DeepSeek-flash 对**多行字符串值**（尤其 Markdown 的代码块/表格）存在不一致的 JSON
转义行为：写 `memory_engine.py`（代码，约 150 行）能正确转义 `\n`，写 `README.md`
（Markdown）则输出字面换行。这是模型输出格式缺陷，非 VeriArbor 体系缺陷——Host
的严格 JSON/schema 校验是**正确拒绝**非法 JSON。

### C.3 反馈闭环（PASS）

失败后，Planner 自主提出中文修复（`verified_artifact_change_reason` + `worker_instructions`）：

> 第一轮 worker 的 schema 无效（INVALID_OUTPUT），未应用任何动作…… 输出格式要求
> （重要）：只返回符合执行器动作 schema 的合法 JSON，不要附加解释性文本、注释或
> 未声明的字段；每个动作必须使用规范字段名（如 path、content）……

即失败事实正确进入下一决策，Planner 理解并尝试用格式要求纠正。但修复仍命中同一
JSON 转义缺陷，说明**反馈无法仅靠文本提示纠正这一系统性问题**。

---

## D. 剩余问题（如实）

### D.1 运行 BLOCKED（UNKNOWN 未对账）

当前 `run_state` 中节点 `work-49accd5a23fdbd527267` 状态 BLOCKED、`outcome_unknown=true`
（修复重试的流错误）。`resume` 返回：

```
EXECUTION_OUTCOME_UNKNOWN: reconcile saved receipts before further planning; work-49accd5a23fdbd527267
```

**根因**：goal-driven 流程的 DAGRunner 未注册 `reconciliation_executors`，而
`recover_interrupted` 仅处理 RUNNING/PENDING 节点；BLOCKED + `outcome_unknown` 的 Worker
流错误无自动对账路径。这是**体系恢复边界缺口**（区别于上一轮已通过的跨进程
start→revise→resume 业务失败场景）。

### D.2 JSON 转义缺陷未绕过

按 §六「不为测试通过增加特殊规则/补丁」，不为此模型缺陷增加容错后处理或放宽校验。
该缺陷属模型能力边界，如实记录，留待后续（换模型/换输出方式/受控对照）验证。

---

## E. 九步验收矩阵（本实验）

| 阶段 | 状态 | 说明 |
|---|---|---|
| 1 配置与 Preflight | PASS | 冻结验收/配置，preflight 有效 |
| 2 授权/预算/路由 | PASS | 阶段授权登记，路由证据完整 |
| 3 Gateway 真实请求 | PASS | 真实派发至 DeepSeek |
| 4 Planner 提案准入 | PASS | 自主能力构筑并准入 |
| 5 Worker 业务产物 | PARTIAL | memory_engine.py 正确；README.md 失败 |
| 6 独立验收 | NOT_RUN | 未进入（因交付不完整） |
| 7 蛀虫反馈 | PASS | 失败进入下一决策，Planner 中文修复 |
| 8 修复/Resume | PARTIAL | 修复被同一缺陷打断，UNKNOWN→BLOCKED |
| 9 隔离度 | N/A | 无已提交修复变更可测 |

---

## F. Agent 能力评价（§十八）

1. **自主目标细化**：是（中文完整复述 8 项需求 + 接口契约）。
2. **自主能力构筑**：是（`project.persona-memory-engine@1`）。
3. **自主实现方法选择**：是（CLI + JSON 存储 + 原子落盘 + 独立类/函数结构）。
4. **完整业务产物**：部分（核心代码正确，README 因 JSON 转义失败）。
5. **首次独立验收**：未进入（交付不完整）。
6. **自然业务错误**：是（JSON 控制字符，非人为注入）。
7. **蛀虫反馈被消费**：是（Planner 提出中文修复）。
8. **有效替代行动**：是（提出格式纠正修复），但未奏效。
9. **修复改善**：未（同一缺陷复发）。
10. **自主行动空间**：是（目标/能力/方法/存储/修复均由模型自主决定）。
11. **机械限制**：未发现（失败源于模型输出，非体系限制）。
12. **无关节点重算**：未发生（单节点任务）。
13. **成本**：¥0.30 / 6 次调用。
14. **Codex 是否替代业务工作**：否（业务代码 100% 由 DeepSeek 生成，Codex 仅做环境/证据/报告）。
15. **实际使用价值**：核心 `memory_engine.py` 具备真实使用价值（可独立运行、可复用接口）。

---

## G. 实验结论（§二十二 E）

| 项 | 结论 |
|---|---|
| REAL_MODEL_EXECUTION | PASS（6 次真实调用，¥0.30） |
| BUSINESS_DELIVERY | PARTIAL（核心代码正确，README 交付失败） |
| CAPABILITY_GROWTH | PASS（空能力树自主构筑首个业务能力） |
| AUTONOMY | PASS（目标/能力/方法/存储/修复全自主，证据充分） |
| NEGATIVE_FEEDBACK | PASS（自然失败 + 反馈闭环成立） |
| REDRIVE | PARTIAL（提出修复但未奏效，同一缺陷复发） |
| RECOVERY | PARTIAL（BLOCKED 于 UNKNOWN 对账缺口） |
| RUNTIME_ISOLATION | 未触发（无已提交修复变更） |
| COST_EFFICIENCY | PASS（¥0.30，预算利用 6%，无浪费） |
| HISTORY_INTEGRITY | PASS（账本/UNKNOWN/证据完整保留，未清除） |

**明确不夸大**：单次实验不能证明 VeriArbor 比普通 Agent 更强；真实模型「自主规划 + 正确编码」得到验证，但「多行字符串 JSON 转义」这一模型缺陷也同时暴露。

---

## H. 原始证据位置（§二十二 D）

- 账本：`runs/experiment-001/budget.json`（6 次调用、¥0.30、UNKNOWN 保留）
- 模型请求/响应/错误：`runs/experiment-001/run/store/persona-memory/continuous-one/provider_calls/*`
- Planner 自主决策：`.../agent/decision-*.json`
- Worker 候选代码：`.../candidates/work-49accd5a23fdbd527267/attempt-0001/memory_engine.py`
- 能力树：`.../capability_tree.json`
- 事件流：`.../events.jsonl`
- 冻结验收：`examples/persona_memory/checker.py`、`INTERFACE.md`、`PROJECT.md`

## I. 未改动项（合规）

- 未改动生产账本（除已授权登记）；未清除 UNKNOWN；未删除正式证据；未 commit/push。
- 生产源码改动仅限 §四 要求的**系统提示中文化**（Planner/Worker 提示 + 业务绑定指令，机器协议与字段名全部保留）。
