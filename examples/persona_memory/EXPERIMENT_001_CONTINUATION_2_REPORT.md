# VeriArbor 实验 001 续行二：恢复原 Run 与真实业务交付（本轮结果）

日期：2026-11-24
执行者：OpenCode（工程管理/体系维护/证据审查）；业务实现：真实 DeepSeek
范围：本轮**零付费**——核对授权、验证恢复边界、完成效果对账、尝试源码修订

---

## 0. 一句话结论

完成「BLOCKED+UNKNOWN 节点」的**真实效果对账**（`reconcile_effects` → NOT_APPLIED，
`verified_not_applied_history` 成立，`EFFECT_RECONCILED` 事件落地）；但正式恢复被两道
边界阻断——① Host 源码已改（dag_runner.py 恢复修复）需 `revise-sources` 源码修订；
② `revise-sources` 要求原 UNKNOWN 的 owner 进程「确证已退出」，而该 PID（33288）因
上一轮编排器 UnicodeDecodeError 遗留的僵尸句柄使 `process_definitely_exited` 安全闸
fail-closed。加之执行窗口已耗尽（剩约 3 分钟），本轮停止新的收费调用并如实报告。

---

## 1. 九步标准流程矩阵

| 阶段 | 状态 | 说明 |
|---|---|---|
| 1 配置与 Preflight | PASS | 冻结验收/配置不变 |
| 2 授权/预算/路由 | PASS | 阶段授权核对有效（本轮开始余 6 次/¥4.70/约 17 分钟） |
| 3 Gateway 真实请求 | 未触发 | 本轮无新派发 |
| 4 Planner 提案准入 | 保持 | 原 `project.persona-memory-engine@1` 已准入 |
| 5 Worker 业务产物 | PARTIAL | memory_engine.py 正确；README/example 未交付 |
| 6 独立验收 | NOT_RUN | 交付不完整 |
| 7 蛀虫反馈 | PASS | 失败已进入下一决策（上一轮） |
| 8 修复/Resume | **BLOCKED** | 对账成功，但 `revise-sources` 被进程退出闸阻断 |
| 9 隔离度 | 已测量 | miss=0、spill=0（对账变更） |

---

## 2. 恢复安全边界核对（§3）

确认 dag_runner.py 的 BLOCKED+UNKNOWN 恢复建立在充分真实证据上：

- 文件效果**只能**经受控暂存 + 正式发布发生（`stage_file_worker` → `in_candidate_workspace`
  → `publish_candidate`），Worker 不直写 workspace；
- `attempt-0002` 候选暂存为空（无文件）、无 publication intent → 足以排除当前 attempt
  产生效果；
- 无此前多轮已提交效果（attempt-0001 FAILED 未发布）；
- 无暂存清理/移动造成的假空（全库无 candidate rmtree/move）；
- 其他 effect domain：`external_network`（Provider，账本内 UNKNOWN，正确保留）、
  `local_process`（run_tests 亦写暂存）；
- publication intent + Receipt 足以证明当前状态。

结论：无未覆盖的真实安全边界，无需补充反例。

---

## 3. 实际效果对账（原 Run，非副本）

对**原 Run**（`runs/experiment-001`）执行 `reconcile_effects`，取得真实恢复事件：

- `EFFECT_RECONCILED` 事件落地（node=`work-49accd5a23fdbd527267`，attempt-0003，NOT_APPLIED）；
- 节点最新结果 `attempt-0003`，`outcome_unknown=False`，
  `metadata.reconciliation={disposition:NOT_APPLIED, evidence_refs:[...], source_receipt_hash:aff64084...}`；
- `verified_not_applied_history(attempt-0002)` 返回 **True**（完整证据链：对账 receipt +
  EFFECT_RECONCILED + checker receipt + 证据引用）；
- **原 attempt-0002 的 `outcome_unknown=true` 完整保留**，账本 `unknown_calls=1` 未清除。

---

## 4. 正式源码修订被阻断（§4）

Host 源码变化（自 `start` 冻结后仅 `dag_runner.py`，`0183d42ebb` → `f76eed2fc8`）：

`resume` 被 `bind_goal_config` 拦截（`frozen config/source changed`），需 `revise-sources`。

`revise-sources` 要求原 UNKNOWN 经 `reconciled_generation_unknown` 证明「本地已隔离」，
其中 `process_definitely_exited(owner_pid=33288)` **fail-closed**：

- `OpenProcess(0x1000,False,33288)` 仍返回有效句柄（428/432），但 `Get-Process -Id 33288`
  显示「不存在」——即 PID 33288 是**遗留僵尸句柄**（上一轮编排器 `subprocess` 读取线程
  UnicodeDecodeError 崩溃，未回收子进程）；
- 安全检查按设计 fail-closed，不能绕过（§4「不覆盖旧身份、不绕过检查」）。

因此 `revise-sources` 返回 `SOURCE_REVISION_UNKNOWN_LOCAL_FENCE_NOT_PROVEN`，正式恢复未完成。

**根因分层**：这是**实验编排器（Codex）的 harness 缺陷**（UnicodeDecodeError 遗留僵尸
进程），不是 VeriArbor 体系缺陷，也不是 DeepSeek 模型缺陷。

---

## 5. 隔离度（§8）

对「对账 BLOCKED 节点」变更（评价范围冻结于变更前）：

- E(c)={work-49accd5a23fdbd527267}，A(c)={work-49accd5a23fdbd527267}；
- MissRate=0、SpillRate=0、CrossTalkRate=0、RestartRate=N/A（无重启）、
  IsolationScore=N/A（restart 项无观测）、safety_pass=true；
- `__host_planning_root__` 锚点与 `attempt-0001` 候选（memory_engine.py）均未触碰；
  对账不重生成无关成果、不重新规划、不重执行已完成效果。

---

## 6. 原 UNKNOWN 保留与资源现状

- 原 UNKNOWN（`be14e968`，GENERATION，INTERRUPTED_UNKNOWN）：**完整保留**，账本
  `unknown_calls=1`，未释放预留、未结算成本、未清 UNKNOWN。
- 累计：6 次调用 / 输入 79880 / 输出 14813 / 费用 ¥0.3005 / 保守占用不变。
- 执行窗口：**已耗尽**（FIRST_REQUEST_STARTED + 3600s，本轮结束剩约 3 分钟）。

---

## 7. 剩余业务目标与后继授权

- 业务：R-MEM-01..07 行为已由候选 `memory_engine.py` 满足；仅 R-MEM-08（README/example
  交付）未完成，且核心代码无需重生成。
- 后继所需（不自动续期、不申请新预算）：
  1. 新执行窗口授权（原窗口已耗尽）；
  2. 待僵尸句柄释放后（或改由 `owner_process_instance_id` 证明进程退出）重新
     `revise-sources` 登记源码身份；
  3. `resume` 继续：局部交付 README/example + 正式提交 + 独立验收（预计 3–5 次调用）。

---

## 8. 结论

1. **恢复机制本身正确**：`reconcile_effects` 以真实证据（空暂存 + 无 intent）将
   BLOCKED+UNKNOWN 对账为 NOT_APPLIED，`verified_not_applied_history` 全链成立，且原
   UNKNOWN 完整保留。
2. **正式恢复被 harness 缺陷阻断**：上一轮编排器 UnicodeDecodeError 遗留僵尸句柄，
   使 `process_definitely_exited` 安全检查 fail-closed，`revise-sources` 无法登记源码身份。
3. **执行窗口耗尽**：按 §1「授权失效即停止收费调用」，本轮停止新派发并如实报告。
4. 未删除历史、未重置账本、未清 UNKNOWN、未覆盖旧授权、未 commit/push、未由 Codex
   代替 DeepSeek 完成业务。
