# 资源授权申请 — Persona Memory Engine 实验 001

状态：**待用户批准**（未派发任何付费请求）

## 一、任务

真实 DeepSeek 通过 VeriArbor 正式执行体系，自主开发 Persona Memory Engine
（本地持久化记忆 + 事实修订 + 历史/来源保留 + 局部隔离 + 可复用接口）。

## 二、模型

| 项 | 值 |
|---|---|
| Provider | deepseek |
| 模型名 | `deepseek-flash`（DeepSeek-V4.1-Flash-1017） |
| 端点 | `https://api.deepseek.com/v1` |
| 上下文 | 1M tokens |
| 最大输出 | 384K tokens |
| 凭据 | keyring（`deepseek`），已配置可用 |
| Planner/Worker | 同一 deepseek-flash（SELF_CRITIQUE） |

## 三、冻结费率（最保守上界，缓存未命中、峰值）

| 项 | USD | CNY（¥7.2/USD 冻结） |
|---|---|---|
| 输入 / 1M | $0.3 | ¥2.16 |
| 输出 / 1M | $1.2 | ¥8.64 |

## 四、资源增量申请

| 限制 | 申请值 | 估算消耗 | 占比 |
|---|---|---|---|
| 累计模型请求 | 12 次 | ~6–12 次 | 上限内 |
| 累计输入 Token | 300,000 | ~150K（Planner 上下文大） | 50% |
| 累计输出 Token | 32,000 | ~20–28K | ~70% |
| 费用硬上限 | ¥5.00 | ~¥0.92（= 0.3M×2.16 + 0.032M×8.64） | 18.5% |
| 执行窗口 | 60 分钟 | — | — |

> 费用按峰值缓存未命中估算，实际（非峰值 + 缓存命中）会更低。¥5 硬上限有充足余量。
> 不采用此前被证明不足的「8000 累计输出」配方；输出预算 32K 覆盖 Worker 多轮写文件。

## 五、冻结的独立验收

- 接口：`INTERFACE.md`（CLI/JSON，add/query/revise/history/sources，CWD 持久化）。
- Checker：`checker.py`（6 场景 A–F 覆盖 8 项要求 R-MEM-01..08），已用参考实现验证
  8/8 通过，且确认能捕获真实持久化缺陷。Checker 对 Agent 隐藏具体输入与答案。
- 已记录冻结哈希：`checker.py = 1d7b91720c...`、`INTERFACE.md = 1d3ee1eb7d...`、
  `PROJECT.md = f6d6a1aac8...`。

## 六、中文本地化

已完成 Host 主流程系统提示中文化（Planner 系统提示、Worker 系统提示、
additional_instructions、execution_interface_instructions、业务绑定指令），
所有 JSON 字段名、枚举、机器协议保持原格式。imports 验证通过。

## 七、准备完成项（均未派发付费）

- 冻结基线：Core `9fac0c0`、Host `6e30806`、Gateway `7380ee4`。
- 项目文件：`PROJECT.md`、`INTERFACE.md`、`checker.py`、`prepare.py`、`growth.json`、
  `prepare_authorization.py`。
- 隔离账本 + 定价证据 + 阶段授权：`runs/experiment-001/`。
- Preflight：除待授权字段外全部有效（需求/Checker/模型路由通过）。

## 八、批准后执行（等待明确批准）

1. orchestrator 填写 config 授权字段（authorization_reference、pricing_reference、
   max_estimated_cost、input/output_cost_per_million）为上述冻结值；
2. 启动真实 Gateway（deepseek 提供方，keyring 凭据）；
3. `authorize-budget` 登记阶段授权；
4. `start` 沿九步流程真实执行（Planner → Worker → 独立验收 → 反馈 → 修复）；
5. 在授权范围内连续执行，不逐次询问；不扩大授权。

## 停止条件

费用/调用/Token 上限、窗口失效、无法安全处理的 UNKNOWN、未授权外部效果、
必要输入缺失、无合法行动、破坏正式状态的体系缺陷。

---

**请确认是否批准上述资源授权（模型 deepseek-flash、12 次调用、300K 输入、32K 输出、
¥5 硬上限、60 分钟窗口）。**
