# 我怎样使用 VeriArbor，以及项目怎样增长

2026 年 11 月 29 日｜SCC 真实项目复盘、教学与产品反馈

这个案例从一份已通过验收的 Twilight 单角色交付继续，增加了多角色剪辑要求。我以用户指定的 Project Agent 身份研究和实施改进，随后经 VeriArbor 把方法提交到原 Run。新版生成了可播放候选，独立验收仍然失败。下次打开同一 Run 时，依然能区分已通过的成果、当前失败和下一步可用的证据。

本文是实操案例。产品定义和正式入口分别见 [VeriArbor 产品边界](PROJECT_OVERVIEW_ZH.md#产品边界冻结2026-11-25)与 [Host 的 Project Agent 操作规范](/F:/CGKN-LeanLoop-V1-20261101/docs/PROJECT_AGENT_BOUNDARY.md)。

## 1. 我怎样把 Veri 用进实际工作

| 阶段 | 我做了什么 | Veri 留下了什么 |
| --- | --- | --- |
| 确定当前成功条件 | 我把旧单角色交付和新增多角色目标对齐。多角色要求分别检查来源、身份、实际播放和待复核内容。 | 原 Run 的必需义务 R12 和当前要求版本。旧单角色 R1–R11 保有各自的交付及回执。 |
| 调查失败 | 我用编辑器和本地工具回看原帧、候选框、轨迹和成片。已知卫兵与枕头误选、披风造型漏选分别形成可重复的开发病例。 | 本地实验留下输入身份、观察和适用范围。我在正式提案里引用影响采用决定的证据。 |
| 正式采用 | 我通过 SCC 的 `agent --resume --proposal` 入口提交 v6。提案指向原 Run、共享视频和定位产物、当前参考库及受影响节点。 | Host 准入、提交能力树、派发执行，并记录来源和回执。恢复时验证旧分镜、候选与轨迹，v6 身份及媒体按新输入计算。 |
| 独立验收 | 我先准备来源绑定的机器视觉观察，再提交正式观察提案。Checker 对同一个已提交的 v6 交付检查血缘、媒体身份和业务条件。 | 验收节点正常执行，R12 返回 `FAILED`。原单角色的 R1–R11 复验通过。原 Run 的整体 `hard_verdict=FAILED`、`complete=false`。 |
| 重开后继续 | 正式会话退出后，我重新建立 ProjectSession，读取当前 R12 的失败。 | 生产 `GoalComposer.prepare_context` 返回失败要求、原因、回执和 SHA-256 可核对的结果引用。原事件流保持一致。 |

日常读代码、看图、选方法和跑实验由我和已有工具完成。目标或公共契约变化、正式采用、受管执行与验收走原来的 Veri 链路。框架职责只在一个具体断点上介入：旧 Host 上下文给了总体失败原因，遗漏了逐要求原因和证据入口。修复位置在现有 GoalComposer，使用正式 Checker 的反例和真实 Run 重开验证。当前 Codex 是交互式 Project Agent，程序自动启动 Codex 的能力本案例未验证。

[原 Run 当前正式状态](/F:/CharacterCut/acfv/var/character-cgkn/arson-identity-repair/local-first/arson-v6-formal.json) · [重开后实际上下文](/F:/CharacterCut/acfv/var/character-cgkn/arson-identity-repair/local-first/arson-v6-reopened-agent-feedback.json) · [实测报告与现行命令](/F:/CharacterCut/acfv/docs/charactercut/VERI_CORE_AND_SCC_IDENTITY_REPAIR.md:489)

## 2. 我实际怎样使用 Provider

先对齐口径。这里的 **Provider 调用**指 Host 通过 Gateway 向 Qwen、DeepSeek 等上游 API 发出的请求，费用、Token 和调用状态计入 SCC 共享账本。**交互式 Codex**指我当前的会话与工具操作，来源单独记录。**本地模型推理**指 SCC 在 GPU 上执行 OWLv2 检测和 DINOv2 身份特征提取。教学时应把这三条路径分别查证。

### 历史真实调用：让上游模型协助规划与取证

早期 SCC 的常规 `agent` 路径从环境建立 Gateway 客户端，核验授权路由和模型。Host 按当轮要求、可用能力和证据组织规划上下文，经 `GatewayCompletionClient.complete` 发往上游。发送前校验最终请求并使用 `reserve_call` 原子预留调用和 Token，随后保留请求身份、发送状态、响应或错误。模型给出的结构化方案要再经过解析、能力解析和准入，合适的本地操作才会执行。

原 Run 的**决策 20**可以课堂逐步讲解：

1. **第一次请求。** 真实 Qwen 看到 R11 失败上下文和可读证据引用，返回纯取证请求。Host 用已授权的只读工具取得材料。
2. **第二次请求。** Host 把材料放回下一次 Qwen 的上下文。上游确实返回，但把取证字段 `context_operation`、`ref` 与执行字段 `edits`、`request_run` 放进同一个对象，并缺少 `decision_audit`。Gateway 终端校验拒绝了它，执行器没有收到方法改动。这次已返回的请求继续占用额度。
3. **复盘与回放。** Host 调整了两种允许动作的提示位置及取证回传说明。用原材料离线回放，纯取证和合法后续决策可分别验证，原混合对象仍被拒绝。离线回放本身没有再调用上游，也没有替模型补出一次历史成功。

账本范围也要说清。原 Run 自己的账本行是 11 次，均为 `qwen/qwen3.8-flash` 规划调用，其中 5 次 `SUCCEEDED`、6 次 `FAILED`。SCC **共享账本**还有别的运行，累计 58 次，按模型计为 Qwen 55 次、DeepSeek 3 次，全部标记为 `PLANNING`，含 1 次 `INTERRUPTED_UNKNOWN`。原 Run 自己的 API 规划槽记录为 12/12。规划槽、共享账本调用次数及 Worker 执行是不同口径。

[历史协议回放与证据位置](/F:/CharacterCut/acfv/docs/charactercut/VERI_CORE_AND_SCC_IDENTITY_REPAIR.md:225) · [SCC 共享预算账本](/F:/CharacterCut/acfv/var/character-cgkn/scc_budget_ledger.json) · [Gateway 预留实现](/F:/CGKN-LeanLoop-V1-20261101/cgkn/providers/gateway_client.py:365)

### 最近一轮：我的决策走 Veri，Gateway 新增 0 次

| 当时需要完成的动作 | 实际使用的路径 | 可检查的证据 |
| --- | --- | --- |
| 查失败、看图、研究并选择 v6 | 当前 Codex 会话和已有本地工具。我自己检查原图、选参考、写提案和验收材料。 | 提案的来源、SHA-256、当前运行记录。会话工作单独记载。 |
| 把方法正式用到原 Run | SCC `agent --resume --proposal` → `ProjectSession.submit_proposal`。这一分支建立 `LocalSubmissionClient`，若调用 `complete()` 会抛出 `LOCAL_SUBMISSION_PROVIDER_DISABLED`。 | 原 Run 的准入事件、v6 身份和媒体回执。提案仍受同一源码、窗口、效果及验收权威约束。 |
| 新视频从零自动建库和导出 | SCC `governed --phase local-cast` 用 `NoProvider` 建立受管会话，实际读视频并在本地 GPU 推理。 | 新片的检测、轨迹、身份、导出和验收回执。成片冻结后才由 Codex 做视觉复核。 |
| 检查同一交付是否满足业务目标 | 通过受管验收提案启动本地独立 Checker，读取实际出片和已绑定的机器审阅。 | R12 检查程序正常执行，业务判定为 `FAILED`。重开后仍可读到该失败。 |

最近一轮使用的是一次有固定截止时间的本地执行授权，Gateway 可派发 **0 次**。收尾核实共享账本哈希未变，仍为 58/60 次、估算占用 ¥5.761460、1 个 UNKNOWN。账面还差 2 次才到上限，即使账面有余额，实际派发仍须同时满足授权、窗口、规划槽及 Token 等限制。本轮的零新增是 SCC Gateway 的统计，当前 Codex 会话的计量未包含在该账本中。

[外部提案分支](/F:/CharacterCut/acfv/src/acfv/scc/agent.py:684) · [正式提交入口](/F:/CharacterCut/acfv/src/acfv/scc/agent.py:1041) · [纯本地禁用客户端](/F:/CharacterCut/acfv/src/acfv/scc/governed.py:24) · [新片正式回执](/F:/CharacterCut/acfv/var/character-cgkn/arson-identity-repair/local-first/new-full/run/SCC_VERI_RUN.json)

### 教学演练：查清实际调了谁、做了什么

只读查看账本的聚合字段即可。下面的命令无需凭据，也不会发起新请求。

```powershell
$ledgerPath = 'F:/CharacterCut/acfv/var/character-cgkn/scc_budget_ledger.json'
$ledger = Get-Content $ledgerPath -Raw | ConvertFrom-Json
$ledger.calls | Group-Object provider,model,purpose,status | Format-Table Count,Name
$ledger.calls | Where-Object run_id -eq 'scc-agent-8-arson-9' |
    Group-Object provider,model,purpose,status | Format-Table Count,Name
$ledger.totals | Format-List api_calls,unknown_calls,input_tokens,output_tokens,estimated_cost
Get-FileHash $ledgerPath -Algorithm SHA256 | Format-List Hash
```

讲解时可以追问两件事。**模型响应被拒绝是否还计数？** 决策 20 的第二次请求已经发送并返回，所以计数。**什么时候可以恢复一次占用？** 历史中有一例发生在提交前，精确请求记录和本地错误能够证明未发送，按原机制恢复了对应规划槽。发送状态不明的历史条目继续保留为 UNKNOWN。对外教学可展示聚合结果和经审查的反例，按内容权限处理原始提示与响应。

## 3. 怎样证明增长发生过

**已采用且被消费的项目经验。** v6 保留了旧库的 46 张正参考，增加了 6 张已有的换装正参考和 4 张卫兵、枕头干扰参考。原 Run 恢复后，身份节点回执和产物记录了实际采用的角色库。三条既知卫兵轨迹及一条枕头轨迹明确排除，Sweetie Belle 的真实轨迹保留。证据链能回答谁提出、用了哪些输入、哪个执行节点消费和哪个结果发生变化。

**同一经验有代价和适用范围。** 在旧同批源点上，v2 命中 31/52 个正例，v6 命中 30/52。另取 20 个镜头，命中从 17/28 提至 19/28。两组误选均增加。新版另有一段把背景挂画选成了 Fluttershy。教学时应同时展示解决的错例、新的回归和正式失败。当前证据支持这次项目内的采用与复用，跨任务泛化仍待测。

**值得保留的候选经验。** 新片纯本地试验中，Rainbow Dash 已有连续候选和正确轨迹，却因正面、侧面被拆成两个角色组而相互竞争。出片后用相同裁图合并经核对的两个参考组，真实消费者找回了该轨迹。另一个顺序读帧原型在新片 174 段上与已提交的源映射逐项一致，测得约 31 分钟降至 3 分钟。这些实验已保存，状态仍是候选，纯本地成片及其失败证据保持原样。

**可验证的框架改进。** 重开的 Agent 能读到这一版本的失败要求、逐项原因和原结果。这项改进有直接回归和真实 Run 读回支持。该案例也记录了一个有代价的保护：源码变动后，旧绑定被拒绝，直到同一 Run 登记当前源码。第二次登记约 58 分钟，保留了既有历史和同一资源边界。

[生产身份产物](/F:/CharacterCut/acfv/var/character-cgkn/ws-agent-8-arson-9/scc-project/agent/arson-cast-identities-v6/cast_identify.json) · [新旧逐点对照](/F:/CharacterCut/acfv/var/character-cgkn/arson-identity-repair/local-first/arson-v6-paired-source-coverage.json) · [参考组消费回放](/F:/CharacterCut/acfv/var/character-cgkn/arson-identity-repair/local-first/new-full-assisted-alias-replay.json) · [顺序读帧对照](/F:/CharacterCut/acfv/var/character-cgkn/arson-identity-repair/local-first/sequential-source-map-full-new.json)

## 4. 课堂演练：用三份记录复核一次正式失败

在有 SCC 本地文件的机器上运行以下 PowerShell。它只读已保存的证据，无需 GPU 或付费调用。课堂分享时可将这三份 JSON 和所选反例打包，替换下方证据目录。

```powershell
$e = 'F:/CharacterCut/acfv/var/character-cgkn/arson-identity-repair/local-first'
$proposal = Get-Content "$e/arson-v6-proposal.json" -Raw | ConvertFrom-Json
$result = Get-Content "$e/arson-v6-formal.json" -Raw | ConvertFrom-Json
$feedback = Get-Content "$e/arson-v6-reopened-agent-feedback.json" -Raw | ConvertFrom-Json

$proposal.edits | Format-Table operation,node_id
$result.current_acceptance.goals | Format-Table id,verdict
$result.current_acceptance | Format-List hard_verdict,complete
$feedback.context | Select-Object node_id,failed_requirements,requirement_reasons,readable_result_ref |
    ConvertTo-Json -Depth 4
```

1. **先看提案，再找真实消费者。** 找到身份和导出节点，说明参考库变化为何影响身份和下游，以及为什么能够续用原视频、分镜、候选和轨迹。
2. **解释三种状态。** 执行成功表示节点生成了可提交结果。业务失败表示有效证据违背了要求。证据不足表示无法作出判断。原 Run 的工程根子目标为 `VERIFIED`，必需 R12 为 `FAILED`，因此整体 `complete=false`。
3. **从回执回到原画面。** 查看 R33 的裁框，确认程序实际消费的是墙上挂画。说出下一次会保留的正例、必要的反例以及需要修改的那一层。
4. **判断经验处于哪一步。** 让学员给换装参考、顺序读帧原型和本地自动建库分别标注“已生产消费”“有界候选”或“已测业务失败”，并为每个判断找一个可核对的文件。

[R33 原画面和候选框](/F:/CharacterCut/acfv/var/character-cgkn/arson-identity-repair/local-first/arson-v6-R33-source-track.jpg) · [测试回执](/F:/CharacterCut/acfv/var/character-cgkn/arson-identity-repair/TestReceipt.json) · [变更清单](/F:/CharacterCut/acfv/var/character-cgkn/arson-identity-repair/ChangeManifest.json)

### 给下一轮 Agent 的交接模板

把模板填进项目已有的提案、实验记录或决策文档。正式字段按项目已有契约填写。

| 需要交接的问题 | SCC 的例子 |
| --- | --- |
| 当前目标和必需要求是什么？ | 原 Run 当前必需 R12，按真实出场分角色导出。 |
| 哪条证据说明具体失败？ | 跟到 R33 的轨迹和裁框，确定错误来源是场景内的静态挂画。 |
| 下一次改哪个消费者？ | 试验让主体判断消费场景中的画框位置和对象框关系，保持定位、身份和片段评价各自可检查。 |
| 哪些东西保持适用？ | 如果源与检测参数未变，先验证并续用适用的分镜、候选与轨迹。 |
| 怎么证明真的消费了？ | 用同一 Run 的执行回执和输入身份核对实际生效的配置，再对同一交付跑 Checker。 |
| 何时保留、何时停用？ | 将明确静态描绘与真实短暂出场同时复验。记录误选、覆盖和未定，失败或样本不足时保留证据及适用范围。 |

## 5. 给 VeriArbor 的产品反馈

| 建议 | 现场依据 | 怎么检验改进 |
| --- | --- | --- |
| 延续当前失败证据的可见性 | 本案例中最影响下一步的是失效的具体对象、要求及原结果。重开后完整读回已验证。 | 用旧完成、有新反证的案例回归，验证当前要求和可读结果引用在恢复后仍一致。 |
| 测量源码登记和恢复的等待成本 | 本次旧 Run 的第二次源码登记约 58 分钟。可做实测的时间受到直接影响。 | 分开计量版本登记、历史产物哈希核验、依赖恢复与实际计算。保留身份和授权校验，先找出真实重复开销。 |
| 提高技术状态与业务状态的可读性 | 原 Run 中同时看到节点成功、工程根子目标通过、R12 失败、整体未完成。 | 让首次看报告的人能指出当前交付、所用 Checker、必需失败项及整体结论。 |
| 以消费证据衡量增长 | 一个保存的参考库改变了 v6 的实际结果，一个等价性测试仍处于候选阶段。 | 要求能指出下一次决策、消费者和产物，并保留失败与回退证据。跨任务复用须另验适用性。 |
| 分开显示 Provider、提案和执行的事实 | 历史中可以出现“请求返回且计数，方案被拒绝”。本轮可以出现“零新增 Gateway 调用，项目提案正常执行”。 | 状态视图同时显示请求是否发送、是否计入、方案是否获准及执行器是否启动。用决策 20 和 v6 外部提案分别验这两个场景。 |

演示的资源边界贯穿整个案例。用户授权一次共享本地窗口，新增 Gateway 调用为 0，累计账本 58/60 和 1 个 UNKNOWN 保留，新片生产用了 0 张 Codex 预制参考。arson 的 v6 使用 Codex 辅助参考。两部影片的 R12 均正式失败，所以本案例能教会学员如何保住证据并继续，整片质量仍需改进。
