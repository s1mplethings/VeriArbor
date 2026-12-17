# 项目日常研发与接入

## 普通接入速查

在项目工作区将 `$cfg` 设为已有配置的路径。新项目按下节设置配置并初始化一次。已有项目直接沿用原配置和 Store。用户任务可以只写“继续改善报告的来源定位，验证跨页样本。”项目规则、双树和证据提供其余工作背景。

```powershell
$cfg = '../project.json'
python -m veriarbor status --config $cfg --focus goal:root --brief
# 发现候选时在本地把状态筛成接口索引
$view = python -m veriarbor status --config $cfg --view discover | ConvertFrom-Json -AsHashtable
$view.state.nodes.Values | ForEach-Object {
    [pscustomobject]@{ id=$_.id; summary=$_.agent_update.summary; version=$_.agent_update.revision }
}
python -m veriarbor status --config $cfg --view use --focus capability:inventory
python -m veriarbor status --config $cfg --focus node:inventory --resources
python -m veriarbor status --config $cfg --full --evidence $ref.path $ref.sha256
```

将 `inventory` 换为实际 ID。已知 Work 时也可直接聚焦 `work:<ID>`。先用摘要发现候选；已有能力读取 Port、版本、限制和引用。只有当前假设依赖实现细节时再读必要源码。最后一条中的 `$ref` 是已有记录的 `ref` 或 `evidence_refs` 中的哈希引用，可加 `--output <新文件>`。

将下列各行分别保存为 JSON 文件，用 `python -m veriarbor record --config $cfg --record <文件>` 写入。按引用顺序登记目标、能力、Work、反馈。示例中的 `inventory.py` 和 `probe.json` 须先在项目工作区存在。最后两条的 `$sha` 和 `$base` 下文给出。

```jsonl
{"kind":"goal","id":"review","summary":"核对库存变化","parent":"root","status":"open"}
{"kind":"capability","id":"inventory","summary":"按库位标准化库存","goal_refs":["review"],"revision":"1","entrypoint":"inventory.py","ports":{"normalize":{"input":"rows","output":"库存映射"}},"limits":["重复库位取最后一条"],"status":"ready"}
{"kind":"work","id":"current-review","goal_refs":["review"],"capability_refs":["inventory"],"status":"in_progress"}
{"kind":"feedback","id":"duplicate-bin","summary":"样例中规范化的同名库位取最后一条","capability_refs":["inventory"],"applies_to":{"inventory":"1"},"status":"done","decision_relevant":true,"observation":{"kind":"observed","conditions":["两个同名库位输入"],"measurements":{"final_quantity":7},"limitations":["只验证了这一组输入"],"evidence":[{"path":"probe.json","sha256":"<替换为 $sha>"}]}}
{"kind":"capability","id":"inventory","summary":"标准化库存，第二版","revision":"2","entrypoint":"inventory.py","ports":{"normalize":{"input":"rows","output":"库存映射"}},"status":"ready","base_ref":{"path":"<复制 $base.path>","sha256":"<复制 $base.sha256>"}}
```

```powershell
$sha = (Get-FileHash -LiteralPath probe.json -Algorithm SHA256).Hash.ToLowerInvariant()
$v = python -m veriarbor status --config $cfg --focus node:inventory | ConvertFrom-Json -AsHashtable
$base = $v.state.nodes.inventory.agent_update.ref
```

用当前记录的 `ref` 作为目标或能力结构修订的 `base_ref`。实现换版时重新声明适用的入口、产物、Port 和状态。观测字段为 `kind`、`conditions`、`measurements`、`limitations`、`uncertainty` 和 `evidence`。需要修订同一观察时沿用 ID，假设另记。

原生工作由 `veriarbor-codex --config <配置> --task <任务> --goal root --until <绝对带时区截止时间> --evidence <新日志>` 启动。在选择下一种接续前，可按需运行 `python -m veriarbor.resource_sample --live`，读取最近请求、当前线程、最近压缩或独立接续及可知的剩余时间。费用、未观测调用和模型内部状态保持未知。自然回合末尾发送一条 JSON，例如 `{"veriarbor":"continue","focus":["goal:review"],"reason":"尚需一次消费者回归"}`；同一格式可用 `compact_continue` 或 `rebase_continue`。工具链结算后再发。终止格式见[原生线程绑定](#在-codex-原生线程中绑定目标)。

绑定目标的 launcher 默认在单次已观测输入达到 64,000 Token 时要求收缩，包含缓存输入。用 `--context-threshold` 设置阈值，`0` 关闭。活动回合收到原生引导后，Agent 在安全边界保留可复用成果和未完成工作，并选择压缩或独立接续。launcher 等回合及相关工具和效果结算后执行。每次自动触发最多尝试现有两种方式，实际后续请求降到阈值以下才重新启用。日志同时记录恢复前后输入和释放量。若压缩后仍达阈值或仅释放至多 10%，下一次触发的引导会提供实测值，供 Agent 选择缩小 focus 或独立接续。阈值可能在结算过程中被超过。

初次启动可另传 `--focus work:<ID>` 或 `--focus capability:<ID>`，`--goal` 仍决定依附目标。根目标在未提供焦点时从发现视图起步。新线程保留当前目标、Work 和能力接口，附带反馈摘要与摘要校验引用。可重复传入 `--retain-feedback <ID>`，把该焦点下已知的关键反馈条件、限制和证据引用随新线程传入。接续焦点也必须可取到这些指定记录。未指定的反馈可用 `status --full --evidence <路径> <摘要>` 精确回读。`status --view use --focus ...` 和 `--view research` 仍可按原方式获取详细上下文。

同一项目运行、目标和任务正文已有活动启动器时，重复启动会退出。普通续行继续使用现有线程，显式接续在确认项目范围、授权和在途工作后创建新线程。只有已交付的 `replay_handoff` 才可合并，其绝对路径和 SHA-256 要指向工作区检查点或调用方声明的产物。新引用、不同范围或容量保护需要重新判断。独立复验单独分派，由相应消费者提供结果。

调用方可用 `--assignment-file <JSON>` 在原生启动器中结算已验收的局部工作。调用方负责确认验收者的独立性、适用范围和结论，提交 `id`、`inputs` 和 `acceptance`，后两项为绝对路径及小写 SHA-256 的引用数组。任务文本可在完成时返回 `{"veriarbor":"finish_assignment"}`。启动器核对文件身份，并在已有原生任务锁内发布结算。任务正文、绑定目标及约束、焦点、输入和验收引用共同决定可否复用。相同结算再次投递直接返回 0，并记录 `assignment_outcome=complete`、`next_action=end_assignment`，同时记录绑定目标当前状态。没有验收引用时保持受阻。未传此选项的旧入口仍按绑定目标约定退出。

锁约束本地启动器进程，异常退出后应先核对已有回执、工具和子进程再启动。通过启动器归档的 `python -m veriarbor.resource_sample --invocation <日志.jsonl>` 可按实际响应 ID 去重汇总其声明的线程与回合。独立子 Agent、未观测请求及实际费用需另有证据。

## 普通项目研发

在项目使用的 Python 3.11+ 环境中，从获准的本地 Wheel 安装并导出材料。导出目录每次使用新路径。

```powershell
python -m pip install --upgrade '<Wheel 路径>/veriarbor-0.1.0a3.post16-py3-none-any.whl'
python -m pip check
python -m veriarbor.onboarding --output ./veriarbor-guide-post16
```

新项目复制 `examples/local-project.json`，给项目设定唯一 ID、根目标及必要要求，让 `workspace` 指向实际工作区，让 `run_root` 指向项目自己的 Store。相对路径从配置目录解析。将 AGENTS 模板中的 VeriArbor 段落并入项目根 `AGENTS.md`，替换 `<CONFIG>`，并改用导出指南的实际路径。按 Runtime 的规则加载同版本 Usage Skill。在工作区用 `start` 初始化一次，再提交具体业务任务或用 launcher 绑定本次授权目标。

从 post15 原位升级时，在旧配置上先读一次 `status --view discover`。安装后重新运行同一查询，核对项目、Run、Head 和当前状态。比较导出的模板、Usage Skill 与 OpenAI Skill，只合并 VeriArbor 接入内容。项目自定义规则、Skill 和配置沿用原文件，若 Skill 有自定义内容就合并差异。已有 Store 直接接续，保留目标、能力、反馈、原件、未结算效果及其恢复条件。导出只写新目录，升级无需 `start`。项目授权继续按原范围执行。

```powershell
$Config = '<项目配置 JSON 路径>'
python -m veriarbor start --config $Config
python -m veriarbor status --config $Config --view discover
python -m veriarbor status --config $Config --view use --focus 'capability:<ID>'
python -m veriarbor record --config $Config --record ./conclusion.json
```

新项目通常只需初始化一次。接续已有项目沿用原配置入口和 Project Head，保留双树、历史经验、执行事实和严格验收原件。Agent 自己决定影响范围、工具、测试、下一步及是否可以交付。已掌握足够信息时直接动手。Agent 可根据实际读取、重复操作和返工调整接续方式，用普通反馈或 Skill 保留经验证且有后续用途的资源经验。普通状态、反馈、结论和 Skill 不要求 Checker、提案、回执或任何额外模型调用。

需要阳光树、能力树或蛀虫原生角色时，Host 可沿用当前项目 Store 的角色绑定，以当前目标、能力或相关 Work 启动签名 Codex 会话。项目级入口、只读收件箱和接续方式见[原生角色接入](PROJECT_ROLE_PILOT_ZH.md)。

`status` 给出项目概览。已知局部可直接用 `--focus node:<ID>`、`goal:<ID>`、`capability:<ID>`、`requirement:<ID>` 或 `work:<ID>`，只需方向时加 `--brief`。已知工作 ID 时，`work:<ID>` 同时取得该工作及当前相关目标、能力与反馈。仅需找范围时先返回目标、工作和能力索引所需字段。已经确定需要项目全局关系或完整内容时，用 `--full` 直接取得当前状态。相关条件可通过重复 `--focus` 在一次查询取得。可用 `--output <新文件>` 将完整 JSON 留在本地，并按字段、引用或源码行段读取。已有快照可用同范围和同明细层的 `--since <文件>`，需要某个已引用原件时用 `--evidence <Store 相对路径> <SHA-256>`。普通概要与简版展示目标和能力导航信息。完整记录由聚焦细节、全量或引用原件提供。只读查询无需生成项目文档。查询退役能力可用 `--focus archive:<ID>`。输出标记其历史状态和原件，可用于回查经验。

普通 `status --full --evidence <路径> <SHA-256>` 也可读取已被修订的本项目记录。
默认概览保留进行中的工作、能力接口及项目范围内或活动 Work 适用的反馈。聚焦详情展开选中的对象，直接依赖和消费者以接口、版本、限制与来源呈现。上层目标提供必要义务和摘要。历史反馈及已失效的版本反馈可通过 `--full` 和原件引用回查。已结案 Work 可直接聚焦。
已授权的 OpenAI 调用可用 `veriarbor-openai responses --project <ID> --config <配置> --goal <目标 ID> --model <模型> --max-output <上限>` 绑定本次委派目标。
stdin 写当前任务及有用观察。用 `--focus` 另选注意力，
每个新决策读取当前目标及相关状态。单次请求结束后，由调用 Agent 判断是否再次委派。
已结束的工具链和工作历史可按引用取回。同层将发现关联到接收方能力或目标，
对方下一次聚焦读取时直接取得。工具接续、预算和外发见 [OpenAI Skill](../.agents/skills/veriarbor-openai/SKILL.md)。

### 选择与改进项目研发方法

从本次授权的阳光树目标出发，用当前差距、已有能力和适用证据选择行动。观察结果可以改变原先的分工、工具用法或技术路线。用现有能力关系、反馈或项目 Skill 保存值得继承的方法及其条件。局部 Agent 可以在自己的职责范围独立形成方法。[项目生长规范](VERI_GROWTH_MODEL.md)

优先使用当前 Harness 开放的编辑、执行、原生并行、Skill 和 MCP。独立委派时传递所负责的目标引用、可用权限和证据入口。子 Agent 可以结束其委派，主 Agent 继续依据自己的整体目标工作。Codex 客户端的手动压缩能力随所用界面和权限而定。当前 Agent 只有实际暴露的工具可主动调用。独立 Responses 的当前状态输入及活动工具链另按 Provider 计量。OpenAI、Qwen 和 DeepSeek 用于按需增加模型与执行资源。[Codex 子 Agent](https://learn.chatgpt.com/docs/agent-configuration/subagents) · [客户端命令](https://learn.chatgpt.com/docs/developer-commands?surface=cli)

### 项目记录的当前来源和适用范围

阶段切换提供一次判断机会。Agent 根据下一步仍需要的细节、活动工具和恢复成本，选择继续会话或请求原生压缩。容量保护仍由 Runtime 负责。支持 App Server 的客户端可在该线程空闲时发出 `thread/compact/start`，等原生压缩项和回合完成后接着工作。只有发起请求回执时，仍需观察完成事件。恢复从依附目标、当前差距、相关能力与必要原件开始，API 决策继续使用其独立的动态上下文。

#### 接续选择与关键测试留证

先估计接续后还需多少请求，以及旧实验、原始工具结果和未决问题是否仍参与判断。同一研究即将完成或仍需细节时保持会话。还要沿原问题工作且大量过程信息已失去用途时，可在结算后尝试原生压缩。注意力转移且目标、能力、反馈和原件足以恢复时，可用独立线程。比较从决策边界到同等交付的完整成本，包含压缩请求、初始化、缓存变化、重新读取、返工和验证。

熟知的能力先看版本、Port、入口、限制和证据。对已存在但陌生的能力，先在本地筛选简短能力索引，再聚焦候选及实际证据。研究中的能力保留当前假设、在用材料和未决问题。缺少记录时，按任务边界查找项目、Skill 或工具，验证候选。对声明与实际行为不一致的 Port，先以微型调用确认接口，再引用原件修订适用版本的认识。

涉及 Veri 机制、上下文效率、交接、复用或科研效率的关键测试，使用现有证据目录或 Store 保存目的、比较条件、源码与项目状态身份、模型与推理设置、原始输入、独立标准、运行入口、结果与反例、实测资源和未验证范围。用路径及 SHA-256 引用关键原件。

对接续测试另留 Thread、Turn、时间、目标、注意力、前后实际投影、实际发送的启动输入、当时的已知和未知，以及当事 Agent 陈述的理由或实验分配方式。记录实际请求和完成事件、接续阶段的可见计量、重新读取、能力发现与调用、错误和返工。对只可从外部观测的部分注明取样口径，计量不可见时记录为未知。后补分析和运行时输入分别标记。敏感原始日志仅在本地留存，默认模型输入只引用完成当前任务所需的原件。

原生压缩事件可用于确认完成时间。计量使用本地 rollout 中与压缩 Turn 对应的记录，可用 `python -m veriarbor.resource_sample <ROLLOUT> --turn <TURN_ID>` 核对。App Server 的实时用量通知可能只反映压缩后的上下文大小；本轮实测中，通知的输入和输出均为零，同一 Turn 的 rollout 仍记录了独立的压缩请求及用量。

#### 在 Codex 原生线程中绑定目标

安装 Codex CLI 后，用以下入口启动目标驱动的普通研发。传入当前项目中已获授权的
目标 ID，例如整体目标 `root`。任务文件写明具体任务和授权限制。Codex 沿用其登录
及权限配置。

```powershell
veriarbor-codex --config project.json --task task.md --goal root --until <带时区的截止时间> --evidence events.jsonl
```

入口在同一项目和 Run 中维持绑定，原生续行与压缩后的恢复都读取当前目标。
新的客户端会话可在仍有效的授权内用同一配置和目标重新启动。Agent 可用精确 JSON
请求下一回合并改变注意力，例如
`{"veriarbor":"continue","focus":["goal:source-review","node:video-evidence"]}`。
`compact_continue` 先请求原生压缩并等待完成。`rebase_continue` 在绑定目标下创建独立原生线程，传入原始任务、当前聚焦状态和未完成义务。项目、Head、权限与截止时间继续沿用。先结算活动工具、外部效果和子 Agent，再在自然回合边界请求。日志记录新旧线程、状态身份及实际完成事件。每个原生回合只接续一次。

准备停止时，以精确 JSON 给出整体判断，`evidence` 提供至少一个工作区相对文件路径。
入口在事件中记录所引用文件的哈希。以下示例中的 `requirements` 填写适用的
必需要求 ID，无适用项时用空数组。绑定目标已有 `open`、`in_progress`、
`blocked` 或 `retired` 状态时，入口不接受 `complete`。

```json
{"veriarbor":"stop","outcome":"complete","reason":"回归和独立样本支持本轮目标达成","evidence":["evidence/result.json"],"requirements":["req-procedure"]}
```

有整体阻塞或证据表明其余路径不值得继续时，分别使用 `blocked` 或
`no_viable_path`，省略 `requirements` 并给出剩余差距、理由和证据。入口将结果记录为未完成。
普通报告结束或判断无效时，入口刷新绑定目标，在授权时限内至多发起一次连续复议。
复议后仍缺少有效判断或续行请求则以未完成退出。正式验收由既有 GoalAcceptance
和独立证据决定。用户停止、截止时间及原生失败仍可结束活动。
未提供 `--goal` 的启动沿用旧的显式续行方式。未接入该入口的普通 Codex 会话可
按本指南接续工作，其结束仍由自身 Runtime 管理。事件文件应保存在本地。

同一事项沿用 `kind` 和 `id`。Work 仅接受 `id`、`kind`、`goal_refs`、`capability_refs`、`status`、`revision` 和 `base_ref`，并且至少链接一个目标或能力。成果、缺口及方法写入相应目标、能力或反馈。旧 Work 的历史内容可用 `status --full --evidence <path> <sha256>` 回查。更改目标或能力的结构、版本及退役状态时，提交当前记录的 `ref` 作为 `base_ref`。`base_ref: null` 表示仅在该 ID 尚不存在时创建。发生 `PROJECT_WORK_BASE_CHANGED` 时读新版本再决定修改，原请求的精确重试仍复用收据。新增关系须指向本项目中已存在的对象。正式结构沿用严格提交入口。

能力和反馈可用 `revision` 标识成果版本。替换实现时使用新版本并重新声明入口、Port、成果文件和状态。能力可用 `limits` 描述适用范围，并用 `evidence` 引用带 SHA-256 的原件。聚焦视图检查已记录的实现身份。普通能力状态表明 Agent 的观察。正式证书由当前验收与证据身份派生。

用反馈的 `applies_to` 将能力 ID 映射到确切 `revision`。`done` 反馈通常退出活动视图。仍影响决策的重要反例可设 `decision_relevant: true`，并写明适用条件。根目标级反馈可用此字段明确声明全项目适用。旧版本反馈仍可用全量状态及原件引用读取。

反馈可用 `observation.kind` 区分 `observed` 和 `hypothesis`。`measurements` 对象、`conditions`、`limitations`、`uncertainty` 和原件 `evidence` 按原字段保存。实测记录的 `evidence` 包含工作区相对路径和 SHA-256。新记录将显式提交的证据原件保存于现有 Store，可通过 `evidence_refs` 回读。修改结构化观察时需更新对应证据。对已有观察提出新假设时使用独立反馈 ID。原件摘要校验内容身份，解释和适用范围由 Agent 结合任务判断。

### 将实际资源用于生产判断

资源消耗是取得成果的成本。用目标差距、已验证成果和后续所需投入选择工作方法，保留必要验证与用户授权。只在有助于决策时读取用量。缓存输入、非缓存输入与输出分开看，推理 Token 已包含在输出时不另计。观察时间、采用范围和来源随观测保留，未知费用或计算量不填零。

反馈可用 `resource_refs` 关联已有调用或工作区内带 SHA-256 的 Runtime 原件，通过 `status --focus node:<ID> --resources` 或相关目标按需查看。引用不会改变既有预算、调用或验收权威。同范围增量需采用相同的资源选项。外部 Codex 有明确授权的原生日志时，可用 `python -m veriarbor.resource_sample <ROLLOUT> [--turn <TURN_ID>]` 读取截至落盘时刻的线程或回合计数。可见响应数与 Provider 总请求数各有口径。

### 保存有用的结果

```json
{
  "id": "source-review-replay",
  "kind": "feedback",
  "summary": "本地回放确认修正后可重新打开来源",
  "reason": "覆盖已发现的空帧反例",
  "goal_refs": ["root"],
  "capability_refs": ["source-reader"],
  "files": ["tests/source_review.py"],
  "status": "ready"
}
```

暂停或更换上下文时，可用 `work` 保存活动指向。研究缺口与待处理事项保存到对应目标，能力入口、端口与相关实现保存到能力。反馈关联经验证的边界、重要反例和原件。

目标、能力、反馈及 Skill 记录至少提供 `id`、`kind` 和 `summary`。可给出实际理由、目标或能力、工作区内文件、工作状态和 `revision`。同一个 `id` 可以追加修订。完全相同的重复提交幂等，重新采用旧版本时可提供新的 `revision`。项目历史保存原件，当前上下文提供最新有用内容。Agent 的自判是 `PROJECT_AGENT`，有源码或测试引用时仍按其实际适用范围使用。历史 Checker 回执仍保持原来源和原验收状态。

`kind` 可以是 `work`、`feedback`、`goal`、`capability` 或 `skill`。目标可用 `parent` 和 `capability_refs` 描述其关系。能力可用 `entrypoint`、`ports`、`depends_on` 与 `goal_refs` 表达可用实现、接口和依赖。普通经验或 Skill 直接记录和复用，通过同一个 `record` 或 `register-skill --record` 保存。工作使用哪些 Skill、是否需要原生子 Agent 或蛀虫由 Agent 自主决定。

### 何时使用严格审计

明确要取得正式独立验收、运行治理或资格证明时使用 `--audit`。下文保留详细的可选严格接口。普通项目功能和自判结果使用上面的默认命令。

## 严格审计从目标接入

安装后可用 `python -m veriarbor.onboarding --output ./veriarbor-guide` 将接入模板、使用 Skill、配置示例和完整指南导出到新的目录。按实际 Runtime 的规则显式加载 Skill。严格配置中的 Checker 和授权由项目方确认。

在项目使用的 Python 3.11+ 环境安装一份 VeriArbor。下面以 PowerShell 为例。

```powershell
python -m pip install '<VeriArbor 源码目录或 wheel 路径>'
$Config = '<正式配置 JSON 绝对路径>'
python -X utf8 -m veriarbor preflight --audit --local --config $Config
python -X utf8 -m veriarbor start --audit --local --config $Config
python -X utf8 -m veriarbor status --audit --agent-context --compact --config $Config
```

配置位于项目内。建议从配置所在目录通过相对路径指定工作区、Run 和 Checker。普通研究与产品修改继续使用项目已有 Agent Runtime。

正式配置绑定用户目标、可观察 requirements、授权范围和独立验收。已有 Run 使用原配置文件作为定位器，Host 选择正式提交版本。首次启动总是需要全新的 `run_root`。已有目录原位接入时，让独立方在批准配置的 `inputs_and_workspace` 加上 `"workspace_mode": "existing"`，再跑同样的本地预检和启动。目录里的业务文件会原位保留。若已有 `inputs` 目录，继续使用里面已有的项目文件时保持 `inputs_and_workspace.inputs: []`。需要导入由 Host 固定的只读副本时，保留一个尚未使用的工作区 `inputs` 路径。对于隔离试验或已确认的迁移，用新的工作区和 `seed_artifacts`，每项提供 `source`、`destination`、`sha256`。现有文件和种子均需独立验收后才可取得正式通过状态。

工作区放产品源码和正常交付。`run_root/store` 保留当前状态、历史、回执和证据。显式 `--output` 用于需要留档的快照或原件。VeriArbor 从配置文件所在目录解析 `run_root`、工作区、输入源、账本和 Checker 文件。`project_document` 和业务产物路径仍遵守工作区规则。旧 Host 或已有冻结 Run 继续使用已验证的绝对路径及原有授权继承流程。

Agent 可以起草配置和 Checker 候选。项目方确认业务要求、授权范围、持久项目位置和独立 Checker 的实现与哈希。下面是新目录的纯本地最小配置，路径和身份按项目替换。可直接运行的配置由[库存生产示例](../examples/stock_ports/README.md)生成。

进入有后继执行 Run 的 Campaign 时，沿用正式起始配置查询 `status --audit --agent-context`。
输出用 `campaign_root_run_id` 表示配置所在 Run，用 `run_id` 表示当前执行 Run。
继承的结果带有 `origin_run_id` 和原尝试引用。此查询的 `proposal_base` 为空时，
以现有 Campaign 入口续行。可通过绑定哈希、角色和任务或要求的正式
`context_documents` 投递反馈连接。接收方在下一次工作上下文读取同一观察的当前建议。
反馈连接格式见[接入契约](PROJECT_AGENT_BOUNDARY.md)。

```json
{
  "project_id": "my-project",
  "run_id": "first",
  "run_root": "C:/work/my-project-run",
  "root_goal": "Deliver a normalized inventory report",
  "requirements": {
    "R1": {"description": "The report contains valid normalized inventory rows", "must": true, "scope": ["report.csv"]}
  },
  "inputs_and_workspace": {
    "workspace": "C:/work/my-project-product",
    "inputs": []
  },
  "completion": {
    "description": "Check the current report",
    "checker_path": "C:/work/controls/checker.py",
    "checker_sha256": "<64 hex characters>"
  },
  "resource_and_effect_limits": {
    "authorization_reference": "<project owner's local scope reference>",
    "max_seconds": 60,
    "max_planning_decisions": 1,
    "max_calls_per_leaf": 1
  }
}
```

工作区、Run 根目录和只读源输入分开。按配置 `inputs_and_workspace.inputs` 的 `{name,path,sha256}` 列表导入输入，工作区内的 `inputs/<name>` 是只读副本。用 `Get-FileHash -Algorithm SHA256 <path>` 读取身份。独立 Checker 通过 `--workspace` 取当前候选，向 stdout 返回 JSON，例如 `{"requirements":{"R1":true}}`。它由有权维护验收的项目方配置和锁定。需要真实 CLI 行为验收时，在 `completion.executions` 声明输入、输出与 argv 契约，再在提案中使用 `local.command@1`；现有 Host 记录子进程的真实观察，Checker 接收 `--executions-json`。普通实验使用 Agent 工具。

### 真实命令和多案例验收

当退出状态、命令参数或独立边界案例是业务要求时，独立方在配置的 `completion.executions` 登记案例。以下两项共同观察工作区的 `inspect.py` 和 `inventory.csv`。第二项用隔离的固定输入，并预期无效数量以退出码 2 拒绝。检查器同时判断 stdout、stderr、输出及行为契约。只声明预期退出状态不足以获得业务通过。

```json
[
  {
    "id": "normal", "interface_id": "inventory-cli", "contract_version": "1",
    "requirement_refs": ["R1"], "input_path": "inventory.csv", "output_name": "report.txt",
    "argv": ["{input}", "--output", "{output}"], "expected_exit_codes": [0]
  },
  {
    "id": "invalid-quantity", "interface_id": "inventory-cli", "contract_version": "1",
    "requirement_refs": ["R1"], "input_path": "inventory.csv", "output_name": "report.txt",
    "argv": ["{input}", "--output", "{output}"], "expected_exit_codes": [2],
    "input_content": "sku,quantity\nA,unknown\n"
  }
]
```

各案例以自己的节点、自己的 `capability_ref` 提交。节点配置例如 `{"executor_ref":"local.command@1","goal":"Observe invalid quantity rejection","invocation_id":"invalid-quantity","entrypoint":"inspect.py","read_paths":["inspect.py"],"requirement_refs":["R1"]}`。在真实观察安装后让对应 Checker 的 `depends_on` 列出全部案例。需要新增公共命令时可登记独立的 `interface_id`。同一 ID 归组的是可共同核验的公开调用和版本。不同正式叶契约若共用 `capability_ref`，可能得到 `existing local capability contract changed`。复用同一能力身份须维持其契约。固定案例若声明了主业务对象为读取输入，主输入改变仍可能触发复验。

支持 `completion.checker_input_protocol: "stdin-json-v1"` 的 Host 可通过 stdin 向独立 Checker 传输完整的 UTF-8 JSON。协议包含 `schema: "GoalCheckerInput@1"`、`requirements` 和 `executions`。Checker 仍接收 `--workspace`，并按原验收格式写 stdout。协议由有权方明确登记并绑定到 Checker 身份，需要取得当前验收证据。已有 argv Checker 可保持原配置。

### 划定独立 Checker 的影响范围

当独立方可以完整确认某组要求使用的 Checker 文件时，可在 `completion.scoped_checkers` 登记独立入口。

```json
[
  {
    "requirement_refs": ["R1"],
    "checker_path": "controls/report-check.py",
    "checker_sha256": "<64 hex characters>",
    "checker_sources": {"controls/report-policy.json": "<64 hex characters>"},
    "checker_args": []
  }
]
```

将入口和依赖文件放在产品工作区与 Run 根目录之外。路径相对配置文件解析。`checker_sources` 应完整列出入口依赖的本地模块、规则和参考文件。共享文件分别进入所有依赖该文件的入口配置。独立入口继承 `completion` 的输入协议、超时和预期退出状态，专用参数用该入口的 `checker_args`。Host 仅在目标的传递要求集合与登记范围完全一致时直接运行该入口。无法确认依赖边界的要求沿用项目原有 Checker。带有 `candidate_production_binding` 的验收流程继续使用整体入口。

身份包含 Python 版本和项目执行时限。Checker 子进程沿用 Host 的最小环境。如果执行结果依赖同版本 Python 下可变的软件环境、外部命令、网络或系统配置，应登记可核对的依赖配置与版本文件；无法完整固定时沿用整体 Checker，并在环境变化后重新核验。

新增独立要求时，沿正常 `extend` 入口登记新的范围。已有通过回执仍须满足原要求、业务证据、已登记的 Checker 和运行契约。改变共享依赖时，所有受影响要求需要复验。把旧目标从整体入口迁至独立入口时，为新身份取得一次当前回执。原回执可用于回查其验收历史。

## 在工作中查询和使用状态

用 `status --audit --agent-context` 获得当前目标、要求、配置与树身份、已提交树及其执行器和依赖、节点状态、结果引用、Skill 索引、组件候选、独立验收和预算/窗口。空树的 `proposal_base` 仍绑定当前配置。若有正在运行的 Session，等其释放后重新获取提交基准。结果的 `ref.path` 相对配置中的 `<run_root>/store`，读取后可对照 `ref.sha256`。以当前状态和正式回执判断适用性，历史文件可用于追因。

工作范围未知时，先用 `status --audit --agent-context --compact` 找当前缺口、节点和证据。已知目标或节点时，用 `--focus` 直接获取相关状态。纯本地入口接受零 Provider 调用和 token 限额，以及空的 `allowed_egress`。

### 从局部目标接续

使用 `--focus goal:<ID> --brief` 或 `--focus node:<ID> --brief` 先看日常概要。按需以原有详细 `--focus` 查询契约和精确字段。使用 `--since` 时，应与保存的快照使用相同的范围和详细程度。验收继续使用正式身份和原件。

下列命令从同一正式状态派生局部、增量与原件视图。使用项目实际的根目标或节点 ID。可用类型为 `node:`、`goal:`、`requirement:`、`capability:` 和 `archive:`。重复 `--focus` 可扩展范围。

```powershell
$Local = @('status', '--config', $Config, '--agent-context', '--focus', 'goal:root')
$Snapshot = Join-Path (Get-Location) 'scoped-status.json'
python -X utf8 -m veriarbor @Local --output $Snapshot
python -X utf8 -m veriarbor @Local --since $Snapshot
```

局部状态提供 `state.nodes`、`state.downstream`、`state.goals`、`state.feedback` 和 `state.dependency_review`。`state.global_requirements` 与 `state.project.resource_scope` 保留全局约束。`state.goal_results` 表示当前独立验收，`revision.proposal_base` 用于正式提案。遇到未知读取范围，按返回的 `unresolved_scopes` 扩大查证。

`--since` 接收同一项目、Run 和查询范围的局部完整快照。`cgkn.application.agent_context.apply_context_delta(base, update)` 校验两端状态身份并生成下次可用的基础。旧快照不再适用时，查询返回当前局部状态和 `fallback` 原因。

需要读取当前局部状态引用的 Store 原件时，使用 `--evidence <相对路径> <SHA-256> --output <新文件绝对路径>`。TaskFeedback 的 `receipt_sha256` 识别规范化的尝试 JSON，读取尝试原件时使用 `receipt_file_ref.path` 和 `receipt_file_ref.sha256`。旧 Host 可按其正式回执中的 Store 引用核对对应内容身份。优先复用现有能力与有来源的历史经验；继续通过 TaskFeedback 修订保存新的限制、支持观察和反例。

| 需要作的决定 | 实际入口或消费者 |
| --- | --- |
| 需求是否覆盖、是否仍缺验收 | `current_acceptance` 的 `obligations` 与 `goals`，检查当前对象和依赖证据 |
| 是否复用已有工作 | 树节点的 `depends_on`、`leaf_contract`、成果身份。DAG 在执行时再次校验依赖。组件可通过 `local.component@1` 调用，使用当前目录的候选身份和输入绑定 |
| 失败如何影响后续 | `node_results.error`、`feedback`、原始 attempt 和 Checker 观察引用。确认适用失败后仅重试被影响的工作 |
| 是否需要模型 | 本地提案走显式 `resume --audit --proposal`；需要 API 时，使用有授权的 Gateway 与 Host 路由配置。旧运行预算和账号登录不授予本次 API 额度 |
| 是否积累新能力 | 在真实重复需求和独立证据出现时，用正式 Capability/Port 或包积累；Skill 匹配依赖已配置任务、目标项目依赖及资格 |

在同一 Run 中，编辑内部实现时保留对外 Port 语义。若输入身份、Port 或适用 Checker 变化，由原配置/提案入口显式登记，再检查影响的真实依赖。已绑定的静态读取身份变化可能需要新的正式能力或经授权修订。原失败尝试仍可查阅。

## 提交与恢复

读取新鲜状态，将 `proposal_base` 原样写入 packet 的 `base`。下面的 `proposal` 示范让登记的 Root Checker 检查当前本地交付。若项目要求先取得执行观察，先声明对应执行节点，并把它们列为 Checker 的 `depends_on`。每个节点单独声明 `requirement_refs`。

```json
{
  "base": {"tree_version": 0, "tree_hash": null, "configuration_identity": "<copy from status>", "goal_plan_identity": "<copy from status>"},
  "proposal": {
    "summary": "Check the current inventory report",
    "reason": "Local implementation and self-check are ready for independent observation",
    "edits": [
      {"operation": "add_node", "node_id": "check-report", "payload": {
        "capability_ref": "project.observe-report@1", "parent_id": "", "depends_on": [],
        "config": {"executor_ref": "goal.acceptance@1", "goal": "Observe current report", "acceptance_goal_id": "root", "requirement_refs": ["R1"]}
      }}
    ],
    "decision_audit": {"requirement_refs": ["R1"], "expected_outcome": "Obtain independent evidence for the current report"}
  }
}
```

```powershell
python -X utf8 -m veriarbor resume --audit --config $Config --proposal proposal.json --source 'User-authorized Project Agent'
python -X utf8 -m veriarbor status --audit --agent-context --config $Config
```

提案成功写入只表明正式接收。查看 `current_acceptance` 和适用 Checker 回执判断是否达到目标。CLI 返回码 0 对应 `GOALS_VERIFIED` 或 `GOAL_PLAN_COMMITTED`。返回 2 时先读配置理由或编译前的 `error_type` 和 `error`。返回 3 时先读 `escalation_reason`、`failure`、`run_summary` 和当前要求。图编辑拒绝可从 `failure.error_type`、`failure.error`、`decision_number` 和同 Run 的 `events.jsonl` 核对。对于尝试失败，`failure.nodes` 提供状态、域、尝试和回执引用；业务 Checker 可以正常运行但给出 `FAILED`，此时读 `current_acceptance` 和 Checker 的观察。资源阻断和 UNKNOWN 以原预算账本和效果回执为准。先确认回执的适用性，再判断是否重试。用新基准提交局部修复，例如 `{"operation":"retry_node","node_id":"check-report","payload":{}}`。如果其他进程修改了配置、目标计划或树，旧 packet 会被拒绝。既有的 `ProjectSession.proposal_base(..., configuration_bound=True)` 和 `submit_proposal(..., base=..., source=...)` 提供相同的 Python 路径。直接调用者应选择当前配置及授权的运行装配。

本地提案的 `proposal_outcome` 分开报告两项结果。先看 `execution.state` 与 `actual_executions`、`reused_nodes`、`failed_nodes`、`blocked_nodes` 判断本次工作。 `EXECUTED` 表示存在本次实际尝试，节点是否成功按列表和回执判断。 `NOT_EXECUTED` 也适用于只提交目标计划或只复用的情况。已知的过期基准、冻结配置或会话拒绝返回 `REJECTED`。再看 `project_acceptance.complete` 和 `obligations` 判断当前整个项目。入口拒绝时该验收快照可能为空，可从稳定入口重新读取。历史回执继续使用原字段。

使用当前 Host 的局部查询或紧凑查询定位能力和证据。需要完整反馈或正式目标条件时，使用 `status --audit --agent-context`。

恢复已有项目时保留项目和 Run 标识、原 workspace、控制配置、Checker、账本与预算和原执行窗口。CLI 的普通 `resume` 会尝试使用有授权的 API 路径。无需模型的工作使用显式提案入口。发现在途或未知效果时查看保存的请求、账本和回执，经原对账机制确认后再重试。经授权的要求或源码变化走 `revise` / `extend` / `revise-sources`，保留原历史。

### 批准配置变更与局部恢复

独立方以现行**完整配置**为底稿。以下命令分别提交批准的扩展与修订，每次都用最新状态中的 `config_identity` 作为相应对象的 `parent_config_identity`，并填入真实的 `authority_reference`。收到 `REQUIREMENT_REVISION_RECORDED` 后检查 `phase` 和状态返回的配置身份。已有 Session 占用时可能先得到 `REGISTERED`，应等原会话应用。下面的[可执行示例](../examples/stock_ports/run_example.py)保存完整配置、实际提案及每一步的 JSON。

```powershell
python -X utf8 -m veriarbor extend --config $ApprovedExtension
python -X utf8 -m veriarbor status --audit --agent-context --config $Config
python -X utf8 -m veriarbor revise --config $ApprovedRevision
python -X utf8 -m veriarbor status --audit --agent-context --config $Config
```

- `extend` 在 `requirements` 添加新项并设置 `requirement_extension`。有单独验收的新增要求时，从 `goal_plan.goals` 读取扩展目标 ID，Checker 的 `acceptance_goal_id` 绑定该 ID。
- 未改变的历史读边界保留原承诺。新目标先按当前证据判断缺口，再把实际负责节点和消费者接入；历史回执照原范围追溯。既有必要要求的版本变化仍需核对实际影响，并由当前 Checker 取得适用证据。
- `revise` 更新被批准的既有要求及其 `revision`，设置 `requirement_revision`。对工作区中可修订的业务对象，登记新 `source: {path, sha256}` 和匹配的 `context_documents`，在修订应用后发布预先保存的新字节。显式重试真正需要重做的起点。Host 从正式图重新计算该闭包内的消费者绑定。可复用的兄弟分支仍保留自己的当前回执。
- 由 `inputs_and_workspace.inputs` 固定的只读来源属于原配置。普通 `revise` 不授予覆盖副本的权限。新的来源需通过单独授权的后继项目配置及输入清单登记，之后核对新旧成果的适用性。没有已验证的同 Run 直接替换接口。
- `revise-sources --config FILE --revision PROOF` 是 Host 源码维保入口。证明须提供 `parent_config_identity`、`authority_reference`、`reason`、所有变动运行文件在身份清单中的键和 `changes` 内的 `before`／`after` 哈希。已有候选、验收与 UNKNOWN 受额外现行约束。业务脚本的编辑走正常 Runtime、业务对象及提案路径。

### Agent 在授权内调整研究优先级

项目方可授权 Agent 根据当前证据自行选择优先级。一次授权可覆盖该范围内的后续判断。使用 `status --audit --agent-context` 确认当前 Run 和 `config_identity`，通过 Host 的 `current_goal_config(store, run_directory)` 读取同一身份的已提交完整配置。项目入口文件可用于查询当前 Head，其内容可能落后于已经应用的修订。

在配置副本中只修改已授权的 `objective_weights` 或 `goal_objective_weights`，在 `requirement_revision` 填入 `parent_config_identity`、`authority_reference` 与证据支持的 `reason`，再通过普通 `revise --config` 提交。若有用户锁定的权重，维持其有效范围。可沿用原比例，沿用时无需提交。未分类的 Requirement 沿用其既有优先级。已分类的子目标继承最近的覆盖或项目默认值。

应用后重新读取目标差距、注意力和最新提案基准。核对必需要求、Checker、原回执与无关节点。即使某个优先级为零，该必需要求仍参与正式验收。顺手更新旧配置文件会失去明确的版本底稿，应保存本次修订文件及其应用结果。

研究评价可先冻结新样本、标签和指标，用 TaskFeedback 保存适用范围、反例及后续判断。将新研究结果与旧 Checker 的结果一起保留。若要将研究评价纳入正式验收，使用独立授权及既有 Checker／Requirement 修订入口。

只调整经验传播时，可在授权的 `revise --config` 候选中修改可选 `context_documents` 的 `feedback_link`。链接文件包含 `kind: "VeriArborTaskFeedbackLink"`、`run_id` 和 `identity`。配置条目绑定文件 `sha256`，用 `roles`、`task_refs` 和 `requirement_refs` 指定受众。Agent 可在状态的 `feedback.linked_task_feedback` 查找适用链接、摘要及回执引用。新建或重写工作区内的链接文件会改变覆盖整个工作区的观察对象，需要按现有规则复核受影响的观察。已登记链接可保持原文件，直接修订其指向的经验并从同一入口读取新版本。修订时保留主尝试的 `evidence_refs`，可在 `supporting_feedback` 引用同一项目谱系中其他观察及其回执哈希。可用关系是 `supports`、`limits`、`contradicts`、`supplements`。

源字节变化且尚无适用回执时，`OBJECT_VERSION_MISMATCH` 会拒绝错误复用。先定位实际消费该字节的最早节点，确认是重生、重验还是需要业务批准的契约变更。独立验收与生产来源资格分别核对，可信的项目业务回执可能仍显示来源资格 `legacy_unverified_provenance`／`INSUFFICIENT_EVIDENCE`。

### 在研究进行中交流阶段认识

多分支需要及时共享反例时，可按 [VeriArbor 使用 Skill](../.agents/skills/veriarbor-usage/SKILL.md) 使用当前 Runtime 的原生委派与消息工具。普通研究和直接交流由研究 Agent 自主处理。

有真正的尝试回执后，可用已有 `TaskFeedback.revise` 给同一身份追加建议版本。观察 `status --audit --agent-context` 的 `feedback.linked_task_feedback` 或受管 Worker 的相应交接字段，核对 `advisory.revision`、精确引用和 `supporting_feedback`。`recommendation_excerpt` 提供已保存建议的前 256 字符，需要完整内容时打开该版本的精确引用。已读取者通过原生消息获知重要修订。读取可选经验失败时检查所选链接的诊断并继续处理其他证据。规则、版本和受众的修改沿上述既有路径执行。

## 已有接口索引

| 入口 | 用法 |
| --- | --- |
| `preflight` / `prepare` | `--config`，纯本地检查加 `--local` |
| `start` / `resume` | API 路径使用正式 Gateway、额度和路由；`start --audit --local` 只初始化；`resume --audit --proposal FILE --source NAME` 编译本地提案 |
| `status` / `report` / `stop` | `status --audit --agent-context [--compact]` 返回当前交接。`report --audit --output FILE` 导出常规状态。`stop` 请求协作停止 |
| `observe` | 用既有独立观察授权和 `--observation-checker`；一般业务提交在提案中使用已登记的 `goal.acceptance@1` |
| `revise` / `extend` / `revise-sources` | 用原配置版本、适用授权和 `--revision` 所需证明 |
| `authorize-budget` | 用 `--authority-reference` 指向当前项目有效授权文件，经原账本登记 |
| `export-component` / `import-component` | `--package` 指向匹配的 manifest 或包；导出还需 `--output` |
| `register-skill` / `export-skill` / `import-skill` / `requalify-skill` | `--skill` 指向当前命令接受的 manifest、选择器或包；导出还需 `--output`。来源与目标项目资格分别核验 |

内部 API Agent 从 GoalComposer 获得 `task_feedback.project_context` 和当前资源、结果、接口。Worker 获得 scoped `project_context`、当前 leaf 与可读输入。在现有协议允许时按引用取得详情，由 ContextPacker 保留必需语义、按需提供可选内容。取得 API 详情可能消耗当前授权内的调用。外部 Agent 读取本地 CLI 交接，不消耗 VeriArbor Provider 调用。

## 从空树生长项目结构

先读业务输入、用户会消费的产物和可能导致错误结论的样本。把观察到的交付条件写成 requirements 候选，注明模糊处、样本、独立证据。把当前选择的算法、依赖库和内部组织留在实现方案。比如，数据交付的验收可以比较独立计算的明细和边界样本；文档校验工具的验收更适合运行真实命令，检查可用引用、坏引用、误报和退出行为。两者的证据决定结构，可以采用一个实现，也可以按有独立消费者的接口拆开。

Project Agent 可以起草配置、可检查的结果、输入清单、Checker 和反例。项目方或已授权的独立验收方确认目标、适用权限和实际注册的 Checker 字节。保留产品目录和验收实现的权限边界。已登记的 requirements 或 Checker 变化走现有的 `extend` / `revise`。提案中提出的细化不能取消已经确认的条件。

阳光树细化使用查询结果的 `goal_plan`。复制全部现有 `phases` 与 `goals`，保留原目标对象，再增补真实的近目标。新项引用已有正式 `requirement_refs`、已注册的 `checker`、对应的 `checker_version` 和 `subject_refs`。现有文件条件通常用 `subject/<工作区相对路径>`，参考当前目标的格式。用 `parent_goal_id` 表示结果细化，阶段依赖只在结果确有先后条件时使用。提交包的 `proposal` 包含 `summary`、`reason`、`edits: []`、`goal_plan` 和适用的 `decision_audit`。请原样复制整个 `base`，其中也绑定计划身份。收到 `GOAL_PLAN_COMMITTED` 表示已登记细化，接下来用新基准提交执行编辑。之后可创建适用于该目标的 `goal.acceptance@1`，在配置中填 `acceptance_goal_id`。

能力树按真实消费者组织。只有下游真的读取生产者结果，才把它写入 `depends_on` 并声明实际 Port 绑定。一个数据表既可由一个程序直接生成，也可在第二个产物实际消费标准化数据时，让标准化结果成为独立能力。代码里的循环、文件打开及单次调试一般留在 Block 内。选择已有方法时检查当前效果、输入与 Port 语义、兼容性和证据。探索一个新方法时先说明能解决哪个已观察缺口和如何比较结果。

本地 Agent 可先用自己的工具实现普通业务代码。需要正式可调用的 Block 时，可以用 Core `veriarbor.component_package.pack` 将 `Block`、`Variant`、文件哈希、`Port` 和 `Contract.create(schema, semantic)` 包成候选，通过 `import-component` 注册。便携 Python 实现声明 `python-json-stdio@1`，从 stdin 读包含 `inputs` 的 JSON，向 stdout 返回以输出 Port 名称为键的 JSON。用 `local.component@1` 和 `package_identity` 提案，声明 `output_paths`。输出文件存放对应值的 JSON 序列化，字符串 Port 的输出同样带 JSON 字符串编码。消费者的 `bindings` 以其输入 Port 为键，每项含生产者 `node_id` 与 `port_id`。新能力使用 `project.<有意义的名称>@1`，同一身份沿用同一公开契约。包导入时仍需当前项目验证。运行时的 Port 及回执校验和产品独立 Checker 各自提供证据。

[库存生产示例](../examples/stock_ports/README.md)演示目标计划包、候选 ComponentPackage、生产结果、既有 Port 绑定和独立验收。消费者同时声明实际的 `depends_on` 和具名 `bindings`，前者决定依赖与重试传播，后者决定哪一个值进入程序。生产者典型叶类型是 `IMPLEMENTATION`，独立业务 Checker 使用 `TEST`。核对节点 `node_results.ref`、`receipt_id`、实际输入输出及业务验收。导入返回 `NEEDS_REVALIDATION`，应在当前项目执行并验收再评估复用。

Port 合约的根 `$schema` 可声明 `https://json-schema.org/draft/2020-12/schema`。此方言随合约进入哈希身份，组件可使用同一 Schema 文件定义。打包继续检查主机路径及非法引用。可移植的片段引用例如 `#/$defs/value`。从 `status --audit --agent-context` 取得执行器接口和当前 `proposal_base`。提案只填公开参数，例如 `package_identity`、`inputs`、`bindings` 和 `output_paths`。叶契约、要求绑定和产物身份由 Host 生成。

### 替换版本与分支边界

Checker 版本变化可使旧验收不适用，即使生成文件和生产回执仍然适用。在 `current_acceptance` 查哪些观察需要重取，再以现行计划的目标 ID 提交验收。对授权输入换版，重试实际变化的生产起点，检查 `actual_executions` 与 `reused_nodes`，由 Host 处理已声明的下游闭包。

**兼容重绑。** 先运行候选生产者。在项目方批准的 `component_compatibility_checks` 中登记兼容测试的相对路径、哈希和观察对象。使用 `local.python-test@1` 对两个已执行的生产者及声明对象独立观察。对既有 `local.component@1` 消费者，在同一提案中更新 `bindings`，引用成功的 `compatibility_node`，编辑相应的依赖，并显式 `retry_node`。Host 核对两侧生产者的输入及效果边界、每个实际变化的 Port、适用回执和测试对象。相关消费者用新输入执行，受影响的 Checker 重新观察，其他成果按既有资格复用。兼容观察只覆盖声明的条件和对象。单个样本输出相同不足以证明兼容。

**限定局部测试的观察对象。** 对实际依赖明晰的 `local.python-test@1`，项目可在批准配置的 `completion.python_test_subjects` 按单个测试的相对路径登记 `workspace` 相对路径列表。其中列出测试实际使用的源码、数据和产物。测试文件本身自动计入。已有 `completion.checker_sources` 精确登记的外部文件可以通过 `checker_sources` 列表引用原键。提案仍用原来的 `pytest_args` 指定该测试。新节点和显式重试按这些对象核对执行与复用。该模式使用独立 pytest 配置，请使测试自己加载已声明依赖。其他测试沿用工作区观察。独立验收仍由正式 Checker 决定，已有根 Checker 节点显式重试时以当前目标的观察对象重新编译。

**非兼容迁移。** 为新接口登记新版本及其实际消费者，或构建受验证的 Adapter，在批准范围内独立取得当前验收。已有回执保留当时的接口身份。现行在位重绑只支持固定消费者契约和直接兼容的输入，改变消费者实现、接口或效果需要单独的正式迁移。

**退役与恢复。** 用单独的 `remove_node` 提案退役已执行并停稳的可选执行叶。确认已有正式要求和目标无需该叶，且不存在真实消费者、活跃 Permit 或未解决效果。用 `status --audit --agent-context` 的 `archived_nodes` 查看历史节点和证据适用性。需要恢复时，在当前批准范围内用正常 `add_node` 再采用，由 Host 重新检查当前契约、绑定和效果并执行，旧回执仍可追溯。要合并能力，先完成逐个消费者的正式迁移，再退役实际达到这些条件的冗余叶。仍被兼容观察、必要目标或其他消费者引用的节点继续保留。[库存生命周期示例](../examples/stock_ports/README.md#结构生命周期)提供完整提案与回执。

已治理的项目 Skill 是可复用策略与资格，和本使用 Skill 的文档不同。注册入口接收 `{manifest, receipt_ids}`，必须属于当前项目，并使用独立回执。导出选择 `{skill_id, version}`，导入是候选，`requalify-skill` 用 `{skill_id, version, receipt_ids}` 取得当前项目范围内的资格。模型选择只有在实际需要 Provider 并有授权时发生。通过正式配置的 `resource_and_effect_limits.models`、可用范围及现行项目策略决定路由，核对持久账本和实际请求。单次恢复或策略/Skill 数量增长不构成递归能力改善的证据。

仓库登记使用 `skill.json` 作为当前资格来源。通过现有 Registry 或 Host 状态查索引，使用既有 Skill 读取接口获得说明。需要实际交付 Markdown 时，可以显式生成候选文档或渲染清单。旧注册目录中的索引和 Markdown 可能是历史展示文件。

已有产物可从原受治理执行或当前独立验证取得证据。正式 Skill 需要可验证的来源能力、契约、当前策略及事务 Checker 血缘。目标验收的 `checker_version` 和事务回执的 `checker_identities` 各有用途。事务血缘缺失时，以 TaskFeedback 记录有适用范围的建议，或保留可重新验证的组件候选。后续可针对真实适用场景独立核验现有产物，沿 [资格规则](CAPABILITY_GATES_AND_SKILLS.md#skill-lifecycle) 取得当前证据。

新需求明确后先查哪些既有对象仍满足原条件。新增消费者可以复用原生产者，修复应从真实失败涉及的最小影响范围开始。提案失败时按返回的拒绝原因重读当前状态。项目存在多个合法需求且提案不能唯一确定所属业务时，用 `decision_audit.requirement_refs` 和相关节点的 `config.requirement_refs` 明示选择。指定 `acceptance_goal_id` 或项目方登记的 `invocation_id` 后，Host 可从对应定义取得该节点的正式需求引用。API 请求中的 `$context_ref` 指向压缩正文，可从公开目标的 `requirement_refs` 直接取得业务标识。将适用的本地经验及失败引用带入下一次行动，长期自主策略调整仍需实际运行证明。

## 项目当前版本与新本地 Run

先以原已批准的配置运行 `status --audit --agent-context`。已经采用项目入口时，该命令
从同一 store 和项目身份查找当前结构，配置中的历史 Run 可继续作为查询地址。
`project_revision_identity` 表示当前选择、配置、树、目标计划的共同身份。
配置绑定的本地提案可沿此稳定入口提交，由 Host 选择当前 Head。仍须原样传入
该 Head 的最新 `proposal_base`，过期提案和指定历史 Run 的其它写入会被拒绝。

一次性采用用 `start --audit --local --adopt-project --authority-reference <批准文件>`。
对已完成切换验证的项目，用 `start --audit --local --next-run <ID>
--authority-reference <批准文件> --output <新配置文件>` 打开另一段本地执行。
批准文件选择 `VeriArborProjectLocalRun`，含项目身份、来源 Run、目标 Run、最新
`base` 和 `provider_calls: 0`。已有 Campaign 的首次采用用公开状态返回的
`project_adoption_base`（如果有），并指名它的实际当前 Run。已暂停、未决 Permit
或 UNKNOWN 需要先走原恢复，运行登记不会增加 Provider 权限。

新 Run 从已有结构和回执开始。正常提交用 `resume --audit --config <项目入口>
--proposal <提案文件> --source <实际来源>`。实际改变的节点仍走原准入和 Checker。

**VeriArbor 换版。** 查看 `status --audit --agent-context` 的 `framework_source_binding`。
在 Core 一致时，需要切换 Host 就在同一个后继批准文件中增加
`source_changes`，值是原样复制的 `framework_source_binding.host_changes`。
`source_run_id` 使用当前 Run，`base` 使用当前提案基准。沿用原
`start --audit --local --next-run` 命令。Host 核对精确差异、来源和 Checker 身份。
已有独立溯源治理的项目继续使用原溯源修订路径。省略 `source_changes`
时，后继仍沿用原冻结源码。换版后，原业务产物继续按 Port 合约和回执核验。
原 Run 的观察保留。使用原 `goal.acceptance@1` 重试受版本影响的目标，让
Checker 生成本次观察。通过 `current_acceptance` 核对当前适用性。

### 目标与测试条件

阳光树可以在既有普通目标记录写入 `test_objective`，分别描述 `behavior`、`conditions`、`supports`、`refutes`。状态更新承接已发布条件。修订这些条件应引用当前目标记录。按 `--focus goal:<ID>` 查询会得到测试条件及 `test_semantics_sha256`。完整视图中的 `ordinary_goal_changes` 分别计数普通目标语义修订和状态变动。普通目标的测试条件用于项目研究，正式检查仍走当前 Checker 修订及独立验收。

在项目侧独立维护检查定义、数据清单和结果。保存运行时看到的目标语义摘要及实际输入版本，通过这些身份判断直接比较、重评或重跑。已有目标没有独立测试条件时，记录可验证范围及仍缺的证据。
