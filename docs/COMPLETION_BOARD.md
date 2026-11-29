# VeriArbor Completion Board (G0–G9)

The single authoritative completion board. Dated report matrices (e.g.
`reports/adaptive-skeleton-20261124/GOAL_MATRIX.md`) are historical snapshots, not
the current board. Acceptance semantics below follow the frozen product boundary
(`docs/PROJECT_OVERVIEW_ZH.md` 产品边界冻结). A goal is PASS only with real
evidence; IMPLEMENTED ≠ CONSUMED ≠ VERIFIED, and adding functions, strategy
objects, loops or model calls is not progress.

Status legend: PASS / PARTIAL / BLOCKED / NOT_RUN / INSUFFICIENT_EVIDENCE.

## G0 — 简洁且稳定的骨架

Core / Host / Gateway 真实职责明确；只有一套正式运行、账本、权限、状态及验收权威；
Agent 执行机制收敛；重复执行/重试/修复/规划控制退出正式运行路径；不增加无实际消费者的
机制；当前正式版本通过必要回归。

产品边界补充：新增机制确实属于 VeriArbor；直接复用成熟 Runtime 能力；不增加普通 Agent
行动的管理成本；无重复权威；退出被替代旧逻辑；不把正常工作变成不必要强制流程。

**状态：PASS**（三文件 76/76 + 六文件 325/325，见 `reports/agent-runtime-convergence-20261125`）。

## G1 — Agent 自主工作

Agent 获得目标后能自主工作：连续读取、编辑、执行、观察和修复；不需要每次工具动作都调用
外部 Planner；能从空能力树开始；能利用已有能力与成果；最终由独立 Checker 判断是否完成。
不强制多 Agent，不强制每个 Block 独立执行者。

**状态：PASS（离线）**（`test_real_admission_executes_requirement_linked_fixture`）。

## G2 — 能力积累与隔离

合法有效成果可保留复用；Block 内部实现变化且 Port 兼容时不影响无关能力；Port 不兼容变化
仅传播真实必要影响；已有候选可在正式事务允许时继续使用；不把普通工具动作强制拆成能力
节点；无安全漏失效或无依据的无关重启。

**状态：PASS**（`isolation.py` 14/14 + `scoped_worker_schema`）。

## G3 — 错误处理与学习

Agent 根据真实工具结果自主修复；非法模型动作被正确拒绝；已有正确成果不因局部失败被丢弃；
错误反馈进入实际后续行动；能区分模型/协议/Host/环境/传输/资源问题；有效经验被后续任务
使用。不要求每次错误运行额外模型分析或反思流程。

**状态：PASS**（`exchange`/`repair`/`finish_reason.failure_origin`/`repair_worker_envelope`）。

## G4 — 动态注意力（项目相关信息与按需获取）

必须信息始终完整；只有当前相关的可选正文进入受控上下文；Agent 可通过合法工具主动取得
其他信息；不重复发送已存在或不需要的大正文；被推迟的正文不从其他路径重复进入请求；不
为注意力额外增加模型调用；不重新实现 Runtime 已有上下文管理。

**状态：PASS**（`test_adaptive_context.py` 235/235，`ContextPacker.select` 真实接线）。

## G5 — 项目自适应与真实方法自由

不同项目可形成不同工作方式；Agent 自主决定合法内部方法；可实际使用已有能力/Skill/MCP/
工具；新项目不依赖历史经验启动；经验与策略有合理适用范围；模型路由在真正需要选择执行者
时发挥作用；路由结果对应实际 Provider 派发。不强制每项目采用多模型。

**状态：PASS**（`test_two_project_environments_*` + `test_session_route`）。

## G6 — 有意义的长期策略改进（最小 RSI）

在有意义的工作/项目边界调整策略；策略实际影响后续工作；调整结果由独立证据评价；合格
评价可持久保存；前一次调整评价影响下一次调整方法；后续调整产生真实行为变化；无效调整
可撤回。RSI 是长期学习，不要求每次内部工具操作触发策略评价。

**状态：PASS**（`test_recursive_self_improvement.py` 6/6；`choose_adjustment_method` →
`apply_context_adjustment` → `evaluate_adjustment` 持久化闭环）。

## G7 — 权限、资源、效果及恢复

所有真实 Provider 调用受唯一预算权威控制；所有实际工具效果受合法范围控制；外部 Runtime
不能绕过账本/Gateway/权限边界；UNKNOWN 正确保守处理；同一 Run 可合法跨进程恢复；最新
兼容版本继承旧项目；不通过恢复退化旧源码继续正常工作。

**状态：PASS**（预算账本边界 + `test_blocked_unknown_recovery`）。

## G8 — 完整体系与管理开销

通过固定 A–H 代表性场景；真实生产入口完整工作；普通内部工作不强制 Planner 调用；不存在
重复运行循环；不存在仅为管理新增的模型调用；无关成果不被重做；记录实际请求数、上下文
大小、时间与管理开销。

**状态：PASS**（A–H 子集 19/19 + 六文件 325/325；注意力/RSI 均为确定性纯函数）。

## G9 — 真实业务交付

通过合法方式恢复实验 001 原 Run；真实 Agent 使用 DeepSeek 自主完成剩余业务；原全部业务
Requirement 通过独立 Checker；正式产物完成提交；Root 真实 VERIFIED；资源、权限、历史及
证据完整。**G9 必须取得有效真实 Provider 授权后才能执行，不允许自行追加预算。**

**状态：BLOCKED**（无真实 Provider 授权；原 Run `persona-memory`/`continuous-one` 未续行）。

## 完成与停止条件

- G0–G8 全部满足：`ENGINEERING_READY / LIVE_BLOCKED`，停止主动架构重构。
- G9 在有效授权后经原 Run 完成真实业务交付；G0–G9 全部通过：`V1_COMPLETE`。
- 不新增 G10 或独立边界管理目标；不把某个 Runtime、工具或临时实现方式变成永久完成条件。
