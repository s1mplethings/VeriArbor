# Architecture

## Unified project runtime

One installation exposes `veriarbor` and `python -m veriarbor`. The entry
delegates to the existing goal-driven application. `src/veriarbor` owns
policy, contracts and identity rules. `src/cgkn` hosts the project runtime,
FileRunStore, Agent context, feedback, executors and optional Provider
adapters. Runtime imports policy. Policy imports no runtime on its API path.
The command module is the executable adapter for that direction.

A project's configuration locates its own workspace and Store. The accepted
goal plan and Checker evidence drive the goal tree. The capability tree,
declared Port bindings and execution receipts drive reuse and invalidation.
TaskFeedback attaches lessons to their observation and formal references.
Shared dependency and audience rules feed the internal and external context
views. The existing identity and authorization rules apply to each view.

### Growth in the use of project capabilities

Project Agents use current goal gaps, reusable capabilities, active Work and
applicable learning to choose and improve how they work. The existing capability
relationships, feedback and Skills can retain a reusable method and the
conditions under which it helped. Local researchers can develop those methods
within their own scope. The native Harness retains its editing, execution,
delegation and session controls. Provider integrations extend the available
resources. See the [project growth model](VERI_GROWTH_MODEL.md).

### Current context for ordinary model decisions

The trees, Work, feedback and receipts are lasting project state. The Active
Crown is their dynamic ordinary decision view. A focus selects detailed nodes and
goals. Direct dependencies, consumers and organization neighbours contribute
interface summaries. Goal ancestors provide orientation and obligations without
expanding sibling feedback. The stable trees serve as the Trunk. FileRunStore
retains revisions, evidence and observations as the Cold Archive.
Use existing focus relationships and references to recover original evidence.
Local roles may select their methods and publish scoped feedback directly for
peer consumption. A coordinator can expand the same project view when an
interface, counterexample or resource conflict affects the overall result.

The ordinary OpenAI adapter resolves the existing project configuration and Head
on each new decision. Its request uses the same scope and feedback applicability
as ordinary status. `done` feedback exits the current view unless explicitly
retained with `decision_relevant`. Retained findings still respect capability
revision and audience. During a
pending function exchange, the caller retains the original input and all replayable
Responses output items, including opaque encrypted reasoning, then appends the
results for the exact call IDs. The next decision starts with fresh input. The
caller controls function execution and can explicitly request complete state.
Every POST reserves against the existing Provider ledger. The formal Gateway
retains its per-role ContextPacker, wire preflight and independent acceptance.
Codex and hosted Agents own their session input and history. Project feedback is
available to independent Responses peers on their next request.

Use the stable kind and ID to revise one ordinary record. The project writer
checks references, cycles and live consumers before accepting a structural change.
Structural revisions require the current `base_ref`. The same lock compares
supplied bases for other updates. Exact retries reuse their receipt. A capability
revision declares its own artifacts, ports and status. A scoped read checks recorded
implementation hashes when determining feedback applicability. Explicit observations
preserve evidence bytes, measurements, conditions and uncertainty. Hypotheses
that challenge observations use a distinct identity. Ordinary capability records
carry Agent qualifications. Formal certificates derive from current authenticated
acceptance, checker and subject identities through the existing certificate adapter.

Work-focused decisions resolve the selected activity pointer to linked goals and
capabilities. For Codex CLI, optional goal binding is a launch parameter of the
existing native thread. It remains fixed as attention changes, reuses current
status and native continuation, and leaves tool procedure to the Agent. At a settled
boundary, `rebase_continue` starts an independent native thread with the original
task and current use projection. An optional initial focus is independent of goal
binding. Discovery shows navigation and critical feedback; use shows callable Ports,
limits, availability and applicable active feedback. Focused research and full
status retain detailed records and original-reference recovery. The same projector
builds initialization and rebase input deterministically. The launcher holds the same Run, Head,
goal, authorization and absolute deadline. Observed native tools and recorded
Provider and formal effects must be settled. An Agent disposition and its cited
file hashes are ordinary run evidence.
GoalAcceptance and the Checker retain their existing authority.
The wire projection folds exact structural duplication and keeps different
records, conditions and provenance independently visible. The full local view
and its history remain available for complex decisions and recovery.

The source binding hashes installed policy and runtime files under portable
package-relative keys. Old Runs retain their original absolute keys and
configuration. Promotion to an authorized successor requires an exact
runtime source diff and the same Core content, including cases where those
unchanged policy files have moved. A new Checker observation is required.

## Development document authority

This section governs development of VeriArbor and its Host integration only.
Generated/customer projects choose their own documentation and methods through
their Project Agent. No mandatory documentation pipeline is added to runtime.

Before substantive architecture, routing, protocol, context, recovery or
acceptance changes, record objective/reason, this design's owning section,
affected interfaces and invariants, retained/deleted/replaced mechanisms, and
at least one counterexample or observable check in an existing report/decision.
Small bug fixes need only a short record. After implementation, compare code,
schema and tests on the captured source identity. A document cannot authorize
effects, change frozen requirements/checkers, settle UNKNOWN or prove PASS.

For key mechanism, continuity, capability reuse and efficiency tests, retain
independently verifiable inputs, outputs, observations and resource evidence as
part of delivery. Keep raw logs in their authorized location and cite their
identity. A later decision can read the relevant evidence on demand. See the
[test evidence guidance](VERIARBOR_USAGE_ZH.md#接续选择与关键测试留证).

Authority ownership: project purpose belongs to PROJECT_OVERVIEW_ZH; frozen
protocols to CORE_GOVERNANCE_V1; capability contracts to
CAPABILITY_GATES_AND_SKILLS; pure policy limits to ALGORITHM, PORT_COMPATIBILITY
and SUBSTITUTION; API surface to PUBLIC_API. Host runtime fields and integration
belong to [the Project Agent boundary](PROJECT_AGENT_BOUNDARY.md) and its schemas and code.
Historical sections below describe their dated scope; later evidence does not
retroactively qualify an earlier source. Current audit and conflicts:
../reports/mechanism-consolidation-20261121/DOCUMENTS.md.

Ordinary project context is projected from the goal tree and capability tree.
Work supplies optional active references, and linked feedback carries scoped
evidence and reusable operating observations. The formal execution planner
remains on the explicit strict path.

The project owns the implementation and its current capability and consumer
relationships. Ordinary product entry points can consume a Port directly.
Native launch, rebase and recovery and configured Responses share the short
instruction in `veriarbor.onboarding`. The native launcher binds the effective
goal independently of information focus. For bound Responses and fresh native
threads, discovery provides navigation and a focused use view supplies the
current interface, applicable findings and evidence references. The research
view expands details on demand. External sessions obtain their scope from the
caller or project rules supported by their Runtime.

The [Growth Model](VERI_GROWTH_MODEL.md) defines current project structure,
growth, information flow and continuity semantics.

Status and acceptance share the existing live subject identity checks. One subject
query hashes a file once when multiple requested directories or file subjects cover
it. The compact CLI view derives from the same verified read. Local submission uses
the supplied proposal and the normal admission/execution authorities without a
model planning scope.

For current routing behavior consult the Host boundary rather than copying its
field definitions here. The dated 2026-11-20 first routing section's statements
that positive attribution is unimplemented and advanced models unverified were
superseded by the following live-experience section, within its stated scope.

## 产品边界与当前架构总览（2026-11-25）

产品定义、Non-goals、职责所有权与边界判断三问的唯一权威在
[项目使命](../docs/PROJECT_OVERVIEW_ZH.md#产品边界冻结2026-11-25)。本节只记录架构层的
职责落点；实现方式可变，本总览随用户确认更新。

### 当前正式组件

| 组件 | 职责 | 实现状态 |
|---|---|---|
| 阳光树（目标） | 用户目标、实际目标缺口、必要要求、独立验收及目标间关系；不规定 Agent 每一步 | 已实现（`GoalAcceptance` / Requirements / Checker） |
| 能力树（Block/Port） | 能力积累、组合、复用、替换及真实依赖；Block 是可替换能力单元，不是一次模型调用 | 已实现（`CapabilityTree` / `Block` / `Port` / `impact`） |
| 蛀虫（学习） | 观察真实结果、错误归因、提取适用经验及长期反馈；不是每步之后的第二 Planner | 已实现（`learning.py` / `context_adaptation.py` / `finish_reason`） |
| 执行地基 | 真实权限、资源、执行效果、状态、证据、独立验收及合法恢复 | 已实现（`ExecutionAuthority` / `DAGRunner` / `FileRunStore` / 预算账本） |
| Agent Runtime | 实际工作：理解任务、内部计划、读写文件、执行程序与测试、观察结果、根据错误修复、调整方法、使用 Skill/MCP/子 Agent、持续到完成或真实阻塞 | 采用成熟 Runtime。正式交付所需的有界执行与独立观察由仓库内运行实现承担 |

### 关键边界

- **普通内部动作不重调 Planner**：Worker 在同一 `execute()` 的 bounded 多轮循环内完成
  读取/补丁/写入/本地测试/协议封套修复，不要求每次修改重过 Planner / TreeEdit / 全局
  Admission / 策略选择 / 上级模型确认。
- **能力树不强制记录普通工具动作**：读取一个文件、改一行、跑一次测试、调一次 MCP 不是
  能力节点；能力树只描述有真实复用、契约与独立验收意义的能力。
- **Skill / MCP / 工具是 Agent 工作能力的一部分**：VeriArbor 不自行实现 Skill / MCP /
  工具选择 / 子 Agent 调度 / 教程生成系统；是否使用由 Agent 自主判断，实际效果仍受原硬边界。
- **确定性机械信息由程序计算**：hash、路径身份、Receipt、账本数据不要求模型编造。

### 实现 vs 目标 vs 待验证

- **已实现**：上述组件的主路径（目标→能力→执行→证据→学习），以及注意力
  （`ContextPacker.select` + `prepare_context` 真实接线）、最小 RSI（`choose_adjustment_method`
  → `apply_context_adjustment` → `evaluate_adjustment` 持久化闭环）。
- **目标架构**：完整生产驱动选模、跨项目经验迁移的统计收益，仍是研究与集成方向。
- **待验证**：真实 Provider 授权下的业务交付（G9）仍未完成；离线测试不代表真实模型自主性。

下方各日期小节是历史记录与决策，描述其当时范围；后文证据不追溯使早期源码合格。当前
生效的职责以本总览与产品边界为准，日期小节中的旧实现规定不自动成为当前永久要求。

## 阳光目标、共享实现与执行地基（2026-11-19）

上方 Requirements/GoalAcceptance 负责用户结果、细化、优先关系和独立判断条件。
正式验收输入及预期不能由 Worker 放宽。解释场景不等于硬编码样例；参考算法、
布局和方法专属临时工作属于可替换实现，不应登记为永久必需的验收目标。
项目也可明确要求产生结果的方法具备通用性、可复用性或其他可验证能力。
这些过程要求和成果要求由同一阳光树维护，由项目 Checker 针对声明范围分别给出证据。
目标权重进入差距优先级、动态注意力和策略比较。验收继续由必需要求及适用证据决定。
Host 配置入口、继承和修订语义见 Project Agent Boundary。
下方 CapabilityTree 保留多对多目标关联，执行依赖仍编译为同一个 DAG。
共享表示多个消费者依赖兼容能力，不要求合并成巨大模块。

Host 公共配置的 `goal` 保留对外能力含义，`worker_instructions` 表达本次内部方法。
旧配置缺少后者时仍读取原指令。改变外部行为仍须新版本或明确兼容迁移；字段形状
相同不是行为兼容证明。每个新增节点可声明自己的 `requirement_refs`，多目标多节点
提案不得把全局关联广播给所有节点。独立局部观察进入各自目标视图，Root 仍保留全部
必要义务，关联本身不授予 PASS。

Worker 在原调用中通过 summary/可选 local_proposal 简述结果、方法与依赖、范围、
资源估计和不确定性。估计没有授权作用；缺失或零估计不阻断合法工作。Planner 选择
生长位置、复用和依赖，地基沿用 Compiler、Admission、Permit、DAGRunner、RunStore
及共享账本落实效果和分配。真实 Gateway 的目标驱动入口要求显式单响应输出设置；
记录请求分配与累计余额，原原子预算预留仍在派发时复核。UTF-8 字节、推理字符、
SSE 事件和供应商 usage 分开，不能将本地字节保护说成供应商 token 计量。

普通 Worker 的 `output_ports` 声明精确输出路径和含义，`read_bindings` 将 read_paths
绑定到生产者/Port/真实依赖。编译不要求未来文件已存在；执行先通过原收据与不可变
产物映射核验已提交内容及 Port 身份，再交给消费者。旧工作区文件不替代收据。
单响应执行配置和观察配置可通过原 revise 登记，需求不变时不写伪造的需求 revision。
仍按目标、判定器、候选和真实依赖判断旧证据适用性。

范围是一次尝试的临时占用；不可变读取可以共享，写入与外部效果继续由原调度器协调。
当前 EXECUTION_MODE 的原 Session owner 可在 A 执行期间处理后到独立 B，提交核验局部
前提而非仅凭全局树版本否定 A。MILESTONE_MODE 的下一目标选择仍有完成屏障，未宣称
所有模式统一。恢复同时投影原失败收据、效果核对、上游 UNKNOWN 与续行条件，不改写
历史失败、费用预留或正式收据。具体证据与尚未覆盖项以本轮报告为准。

## Project Agent boundary

VeriArbor does not attempt to be the strongest general-purpose planner. A
replaceable Project Agent supplies proposals; VeriArbor supplies admission,
contracts, effects, execution progress, evidence, acceptance, impact and
lifecycle. The boundary is:

```
Project Agent -> ProjectProposal -> Admission -> TreeEdit -> CapabilityTree
```

A Project Agent can propose an operation, a repair strategy and a resource
preference. It cannot mutate the authoritative tree, declare acceptance, or
mark an unimplemented node as a reusable capability. The embedded planner is a
fallback Project Agent and uses the same admission path.

The Project Agent chooses a whole implementation or multiple independent nodes.
Admission checks declared dependencies, contracts, effects and explicit resource
limits; there is no mandatory frontier count, phase sequence or directory layout.
Future implementations need declared producers and receipt-qualified consumption.

Dependency direction: CGKN -> thin conversion adapters -> VeriArbor. VeriArbor
never imports CGKN, Promotion, a provider, a concrete store, or experiment code.

V1 production policy centers on `block`, `port`, `contract`, `effects`, `variant`,
`certificate`, `adapter`, `compatibility`, `expansion`, `dedup` and `substitution`.
A leaf is a replaceable Block. Parent composition and execution remain in CGKN.
The replacement boundary is input + output + effects, not a module hash.
Verification proceeds Block -> Edge -> Local Composition; milestone slices
remain for new capability completion and final independent acceptance.
`impact.plan_impact` composes those policies into a change plan: affected
downstream consumers, changed input-side producer supply, explicit adapter
scope, one-hop breaking expansion and reuse decisions from host-authenticated
verification-key fingerprints. Structural `IDENTICAL` alone never authorizes
consumer reuse: the changed block must have a current authenticated PASS, the
host must prove the external context unchanged, and each reused consumer needs
its own scope proof covering the relevant behavior. It does not execute or
authenticate checks.

The following older APIs remain compatibility/optional experiments, not V1
completion gates. `model` carries generic serializable inputs. `graph` validates and reduces the
semantic obligation graph, including optional versus required children.
`verification` reduces qualified
evidence and computes readiness. `learning` normalizes strategy identities,
matches scoped nogoods, minimizes checker-reproducible conflicts and recommends
an earlier relevant checkpoint. `lifecycle` manages certificate validity and
bounded active projections. `search` estimates proof costs and selects probes.
`scheduling` builds resource conflicts and chooses independent batches. `review`
classifies actual model identities and evaluator controls. `protocols` defines
ports for host implementations.

There is no executor implementation, planner, scheduler runtime, project
database, accounting ledger or Corpus in this library. The host is responsible
for locks, durable transactions, path normalization, provider identity, actual
version checks, UNKNOWN reconciliation and external-effect approval.

The compatibility obligation reducer receives already-authenticated goal rows;
it preserves the previous host semantics. The richer `rollup` API requires
explicit integration, acceptance and declared handoff evidence. Merely moving
the compatibility reducer does not prove the host has supplied every possible
hierarchical check. Such claims must be backed by product acceptance.

Certificates are rebuilt from current acceptance, with original receipt and
provenance hashes. Their serialized projections are not authoritative state.
Active Crown never drops mandatory obligations to meet a context limit: the
host must expand the limit or apply backpressure. Cold Archive hydration checks
the supplied immutable hash before returning historical bytes.

V1 does not introduce a global semantic graph, clause store or search scheduler.
Default host slot allocation is deterministic admission order. Existing DAG
resource conflict checks still prevent overlapping writers and side effects.

Capability semantics and strategy reuse now add `capability` and `skills` pure
policy APIs. The host's existing Proposal Admission, ProjectSession, DAGRunner
and FileRunStore integrate five independent quality gates, scoped input evidence,
goal-linked proposals and lazy Skill reuse. Parent quality needs its own outcome
contract; historical ACCEPTED and reusable strategies grant no current Utility
PASS. See [Capability gates and skills](CAPABILITY_GATES_AND_SKILLS.md) for the
contract, lifecycle, project-isolation rules and migration boundary.


## Documents, context and agent handoff

| Boundary | Responsibility |
| --- | --- |
| Core | Pure admission, progress and evidence policy; frozen protocols, no document runtime |
| Host | Bind current state, prepare bounded context, enforce effects, persist receipts and resume |
| Project Agent | Choose decomposition, research, capability proposals and revisions |
| Worker | Implement the current leaf goal inside its admitted contract |
| Project | Independent goal, tree, authority, evidence and budget lineage |
| Contract | Formal interfaces, read/write scope, effects and execution constraints |
| Document | Human-readable intent, assumptions and design rationale; advisory only |
| Evidence | Version-bound observed facts authenticated by existing authority |

The goal-driven Host uses `GoalComposer.project_context` to project current
GoalAcceptance, leaf contracts and recent admitted DecisionRecords into existing
task feedback. Worker uses the same projection with its actual current leaf goal.
No handoff database is introduced. Reasons are public decision summaries, not
hidden chain-of-thought. Resume reads committed state and existing records;
old prompts and Markdown cannot overwrite the active leaf contract.

`ContextPacker.documents` selects explicitly declared workspace references with
role/task bindings, full/snippet/hash-bound summary/reference modes, file and
UTF-8 byte limits, path checks and omission reasons. Applicable duplicate declarations
merge required/role/task references under one verified content identity; differing
declared hashes or incompatible projections are rejected. Required formal inputs are
still verified and supplied through the existing Worker contract path. The
independent Checker receives its frozen definition, not this advisory context.
Final requests remain visible in existing provider-call records; source bytes,
selected document bytes and final system+user bytes are different measurements.
No token usage or cost is inferred from byte counts.

Goal-driven configuration may reuse a workspace-relative `project_document`.
New projects on the storage-converged Host use the existing structured handoff
and read declared documents. Older Host versions may materialize a derived
`PROJECT.md` under `inputs/runtime-results/project-<identity>/`. Existing owned
projections preserve their compatibility and conflicting edits stay visible.
`project_notes` holds mutable assumptions and design notes. Confirmed requirements
remain in formal configuration and GoalAcceptance.

Optional `context_documents` entries declare `path`, `roles` (`agent`, `worker`),
`task_refs` (node IDs), `mode`, optional `sha256`, `line_ranges` (inclusive,
one-based), and a hash-bound `summary`. Workers receive text only with an explicit
task binding. Selection defaults to four files / 12,000 material bytes, with a
1 MiB per-source read limit. Documents cannot grant file access, change effects,
remove requirements or replace the frozen Checker. Agent requests for further
public context continue through the existing scoped resolver and call budget.

Ordinary edits to the derived projection area do not change workspace identity.
A document deliberately bound as a formal input remains version-sensitive;
there is no blanket Markdown exemption. Internal algorithm replacement follows
ordinary Proposal / Admission / TreeEdit and existing invalidation. Significant
changes retain requirements and public reasons in existing decisions/reports;
no mandatory ADR, new Gate, Agent, runtime or registry is required.


Complete-project delivery is distinct from the goal-driven runtime projection.
The existing `SoftwareProjectGenerationService.run_profile` accepts
`delivery_kind: "project"`. Its operator-owned requirements must declare
PROJECT.md and AGENTS.md in existing `artifact_layout.support`; absent declarations
are rejected, not silently granted write scope. The original Agent/Worker path
produces these files as governed candidates. The original provenance check,
post-build finalizer, local packager and canonical manifest include their exact
bytes. The Host does not write unreceipted documentation into a verified product.
Profiles without this declaration retain their existing scope; single-file
outputs are not automatically expanded into repositories.

The Worker receives original intent, current formal requirements, source hashes
and run/contract references through the existing project-context hook, including
semantic worker packing. Declared public outcomes are not proof that a user
confirmed an inferred story. Existing/custom or externally modified project
documents are preserved: automatic resume requires the current bytes to match
an authenticated successful Worker result. Otherwise explicit adoption through
the existing source/revision authority is required; no inferred authorization.
The same-run requirement API supports explicit Host/user amendments via
`run_goal_driven.py revise`. It checks the exact parent configuration, retains
budget/effect/source lineage and historical requirements/plans/checks, and changes
only the affected current clauses and goal conditions. Existing production
provenance contracts still require their own contract-revision path; the generic
API refuses to silently replace them. Worker proposals cannot invoke user revision.

A context document may be marked `required: true` with explicit dependent
`task_refs`. If its requested text is missing, stale, reference-only or over
budget, the context audit reports `missing_required`. GoalComposer rejects edits
to those tasks and LLMExecutor stops their dispatch before calling a Provider.
Unrelated work remains admissible. Existing hash-bound summaries can supply the
needed portion; formal read_subjects remain mandatory and separately verified.
The existing public resolver has no filesystem loader: an unserved required
file is a scoped missing prerequisite, never silently treated as supplied.

## Dual trees and bounded growth (2026-11-18)

Requirements and their existing children/dependencies describe required outcomes.
Additive `goal_plan` entries can describe near goals with `parent_goal_id`, retaining
the independent root condition. CapabilityTree describes methods; its task/goal
references are many-to-many evidence links, not proof of business coverage. A
method replacement or optional branch archive does not remove a user obligation.

Distance means useful conceptual refinement: concrete scope, observable conditions
and cases with sources. It is not elapsed time, cost, difficulty, similarity or
tree depth. `capability.growth_decision` exposes candidate information separately
from result contribution. Repeated identical facts add nothing; different wording
is still UNVERIFIED, not semantic progress. Natural-language equivalence remains
an explicit uncertainty. Independent acceptance decides outcomes.

Shared aspect defaults live once in Core: meaning USER_CONTROL, behavior BOUNDED,
implementation EXPLORE. A project's `growth_constraints` JSON references
`veriarbor.growth@1` and the existing `requirements` field, declares mutable_scope,
and optionally tightens aspects globally or via requirement_overrides. Scoped
overrides propagate through Requirements children for that aspect only. Unknown
fields/references and relaxations fail. Host Admission checks the actual file and
write scope; tree commit and Permit effect/commit validation recheck its hash.
Existing interface/effect/budget admission remains authoritative. This is not an
automatic natural-language semantic judge or permission grant.

The normal goal-driven entry accepts bounded `max_parallel` (1–32). Isolated file
Workers opt into the existing DAGRunner resource checks; exact conflicting paths,
extensible workspace roots and external processes retain conservative exclusion.
There is no whole-goal-tree or whole-level planning barrier. Worker configs and
Permits bind relevant requirement hashes; absent detailed dependency information
binds all clauses. Relevant revisions stop old Permit effects/commit, unrelated
clauses do not. Candidate publication retains the existing receipt authority.

Root Checker boolean measurements use explicit `valid_exit_codes` (default [0]).
A valid false observation is FAILED; missing measurements, malformed output,
undeclared exits or a changed subject are INSUFFICIENT_EVIDENCE. Checkers must
actually measure declared business conditions; IDs and hashes alone provide no
semantic proof. Auto-completion also retains the critical capability gate used
by explicit finish.

Context documents may bind requirement_refs before the Agent chooses task IDs.
Host resolves these to current task bindings, preserving required-context stops,
file_purpose, revision, source hash and UNKNOWNs. The existing original-intent
document is historical; active clauses are projected from authorized revisions.
The prepared practice-summary task and offline evidence are described in
`reports/dual-tree-20261118/REPORT.md`; offline controls are not autonomous growth.


## Historical baseline: current evidence applicability (2026-11-18 follow-up)

This section records the earlier implementation and its known gaps. Its separate
configuration-event authority and synchronous G7 limitation are superseded by
the main-path consolidation below; it is retained as the replaced decision.

GoalAcceptance retains immutable historical checks and separately compares their
current applicability: complete structured requirements (including semantic
`depends_on` closure), condition, checker version and subject references. Source,
scope and observable conditions are not reduced to descriptions. Subject values
still require exact matching and authenticated execution receipts. Historical
records lacking the new applicability binding require a fresh check; they are
not rewritten into current PASS. Checker definitions bind source, declared
supporting source hashes, arguments, protocol exits and optional structured
requirements input. `completion.requirements_argument` is an explicit checker
interface, not a model input or inferred semantic interpreter.

Requirement `depends_on` denotes semantic prerequisite; task `depends_on` is
execution ordering. Host compilation includes semantic closure and known producer
read scopes. Permit validation refuses incomplete semantic bindings and rechecks
relevant hashes. This does not prove arbitrary undeclared dependencies absent.

Required documents validate current bytes before recognizing already-loaded
identity; a path name or old/unknown hash cannot discharge required context.
A read-subject hash may be refreshed through repair only when a retained user
revision and the exact current formal document source binding authorize it.
ContextPacker and the actual Worker request remain the consumption path.

`revise` and `revise-sources` return after registration; they do not start a
Provider, consume stop requests or execution windows. `prepare`, preflight,
status, report and resume resolve the same authenticated configuration event
lineage, including GOAL_CONFIG_REVISED. Status/report expose current acceptance
separately from historical invocation results. Authorized strategy revisions
retain the initial immutable declaration and add hash-named declarations in the
same run store. application.lock now covers config commitment only; session.lock
still protects the unique running owner. The synchronous runner still prevents
late independent planning during execution: sustained concurrency G7 is **not
implemented**, even though existing independent Workers can overlap.

Optional isolated candidates under EXPLORE can be admitted where BOUNDED lacks
current compatibility evidence; neither can replace a bound consumer by changing
protected contracts. Near-goal refinement checks retained plans for duplicate
facts across resume. This is finite structural policy, not proof of natural
language equivalence or a fully implemented facet planner.

The exact implemented coverage and unresolved gates are recorded in
`reports/current-evidence-20261118/ACCEPTANCE_MATRIX.md`. The synthetic order
example contains specifications and checkers, not an autonomous business CLI.
## 2026-11-18 主路径责任收敛

本节是当前路径说明，替代上一节中的独立配置事件权威和同步阻塞决策。替代原因是连续修订需要一致发布、原 owner 需要在执行期间消费后到目标；受影响契约与检查登记在既有边界清单和本轮报告中。

Host 的 `revise` / `extend` 先登记不可变命令，原 ProjectSession owner 消费；无 owner 时仍调用同一个应用函数。`GoalAcceptance.change_requirements` 在现有验收文件中同时发布要求与不可变配置的提交指针。配置事件是可恢复的审计记录，不再独立决定已发布版本。精确父身份在登记和应用时分别检查。

编译器先完成所有图编辑，再通过 `resolve_requirement_bindings` 从正式 intent、最终读取与 producer 依赖重算绑定。Admission 和 Permit 使用同一 resolver 复核。未知归属保守扩大语义依赖，不扩大文件权限。旧证据不会因补上当前 hash 自动成为 PASS。

原 DAGRunner 保留协调器与在途执行，在同一 owner 中暂退以处理后到命令；规划等待期间仍处理命令和完成通知。树版本保留追踪用途，Permit 另绑定相关节点的身份、实例、owner、要求、契约、输入与 producer 收据。旧快照提案需证明局部前提未变，再重新走 Admission。

可运行产品通过既有 `local.command@1` 的声明调用执行。Host 捕获 argv、程序/输入/要求身份、退出状态及隔离输出，Root 只读取经 authority 验证的正式依赖执行记录；静态正确 JSON 不能替代 CLI。这里的临时目录是产物隔离，不是操作系统沙箱。

正常 handoff 提供当前声明调用目录，供 Agent 发现 invocation_id。operator 冻结的可选 input_content 仅在本次临时输入中使用，公开编译配置只含其内容身份；执行器在调用前核验当前声明与 Permit 所绑定的契约。Root 要求收齐该目标的全部声明观察，并再次核验实际调用输入身份。订单示例的原始合法输入、合法边界输入与空 CSV 拒绝属于同一个必需 Root 验收，不能由一次合法输入调用代替。

已有消费者的 Port binding 替换须引用 operator 冻结的兼容测试及真实 producer 收据，经正常 Admission 后执行消费者复验。有限测试不证明普遍等价。确定性组件重新产出相同字节可记录为 `REVERIFIED_UNCHANGED`，不计新增实现进度。


2026-11-19 验收证据关联修订：现有 execution/contracts 统一计算同接口候选身份，绑定实际入口、调用模板、非用例输入的声明读取（代码及行为配置）和完整用例契约。local.command 记录，Root 验证正式收据后检查组合完整性与一致性；不同接口由 operator 的 interface_id 明确区分。Python 是当前示例 adapter，不限制通用用户的技术选择。

GoalAcceptance 在同一原子需求提交中按变更前后语义闭包重投影受影响的自动目标；自定义条件仍要求显式修订。真实调用已声明的依赖随 Root 收据绑定，原 Session 主体刷新及 status/report 读取这些依赖的当前身份。历史证据不删除，无关文件不扩大为全 workspace 失效。本轮限定验证记录见 reports/acceptance-fix-20261119/REPORT.md，不更新旧全量资格收据。

### Worker 申请驱动尝试分配（2026-11-19 本轮限定主路径）

Host 区分原用户授权 `worker_allocation.write_roots/max_response_output_tokens`、
当前节点 `leaf_contract.target_scope/response_output_tokens` 和 Worker 的
`local_proposal.request.write_paths/max_output_tokens`。前者来自正式配置，后者不是权限。
Worker 仍自选方法；本次已实现写文件范围和单响应输出上限申请，不宣称完整资源市场。

LLMExecutor 收到改变分配的申请后保留整个响应为 pending_proposal，当前批动作尚不应用。
ProjectSession 验证失败尝试收据，经原 Compiler 重编译并交原 Admission；合法范围形成新树提交、
新尝试和新 Permit，随后 Worker 获得实际授予值并继续。旧 Permit/收据不热改。
无需新 Planner；已有适用分配直接复用。估计缺省/零不阻塞；明确申请按授权上限与原账本余额收紧，
原 reserve_call 在最终请求派发时原子预留，UNKNOWN 保守占用保留，不建立另一个预算账本。
本轮使用两次离线响应验证这一顺序，不宣称新协议已获真实 Provider 自主验证。

普通 Worker 静态 read_paths 必须存在；read_bindings 指向合法生产依赖 Port 的未来输入可暂不存在，
消费前仍验证正式提交及当前内容身份。Schema、运行约束和实际动作检查使用相同边界。

公开 `ProjectSession.proposal_base` 和 `submit_proposal` 接受来源、提案与准确基线，
恢复匹配的权威树/版本；旧提案仍被拒绝。局部目标 PASS 不关闭尚待执行的 Root 独立观察。
`run_goal_driven.py observe` 经既有配置修订/GoalAcceptance、Session 和 DAGRunner执行本地观察，
迁移前验证业务收据与文件身份，绑定当前 Host/Core 与 checker 身份；禁止 Provider 派发，旧窗口不变。
观察调用错误为证据不足，不证明业务算法错误；业务断言失败与有效 PASS 仍由独立判定给出。

限定证据：reports/foundation-allocation-20261119-221245。Persona 整体仍未交付。

### 2026-11-19 bounded confluence continuation
Worker allocation remains Session → Compiler → Admission → new Permit → execution. The public `submit_proposal` consumes exactly one supplied proposal; it does not buy another Planner decision when Root remains open. Retry roots can be a batch, with the union of their actual downstream closures; existing local premise and successful-node invalidation checks remain. Admission rejects overlapping unordered filesystem writers; declare the real dependency or use disjoint effects. Archival additionally requires no active Permit. User obligations are retained independently of optional implementation nodes.

The two-consumer confluence/retirement scenario in `reports/branch-confluence-20261119-231947` timed out before completion: multi-root migration is implemented but not qualified by this round. Do not interpret schema compatibility, these edits, or preserved historical observations as current confluence success.


### v0.1 开发者预览范围冻结（2026-11-20）
当前开放局部契约、Worker 申请→原 Session/Compiler/Admission 新分配及 Permit→执行提交、独立观察和公开恢复。目标与验收归上方，方法由 Worker 选择，Planner 协调依赖和缺口。普通静态输入必须存在；合法生产 Port 的 read_bindings 可以指向未来产物。
本版在同一通用 Admission/提交锁边界拒绝分支退役、已有绑定合流，以及涉及 ACTIVE Permit 或未核对 UNKNOWN 效果的相关热修改；停稳后可正常修订。不相关分支仍可推进。写入冲突复用执行层路径规则，同时比较 target_scope 和 component_roots。

2026-11-29 修订了既有绑定及退役的全面冻结。Admission 和图提交锁共用转换验证。既有本地组件消费者可在固定自身契约的前提下，按实际 Port 接口和当前生产、独立观察证据显式重绑及重试。已执行的可选叶独立退役时，当前图引用、必要目标、活跃执行及未解决效果仍受保护。提交使被移除或重绑影响的当前结果资格失效。历史回执保持可认证。重新采用走当前准入、执行和验收。参见[使用手册](VERIARBOR_USAGE_ZH.md#替换版本与分支边界)。
已明确证明未发送的本地停止可撤销对应 Permit 并结清本地资源决策；上游 UNKNOWN 不因此释放。公开恢复仍恢复相匹配的权威树与版本，不以节点成功代替 Root 观察。
本轮 V1–V3 限定证据见 reports/developer-preview-20261120-000837。G1/G3 未闭环，发布状态 BLOCKED；不是完整架构资格。真实 Worker CLI 的解包行为检查通过，但正式观察缺少入口发现清单，Root 仍证据不足。未来应简化入口发现及局部失败反馈，不能把此方法清单升级为用户永久义务。


### 零 Provider 的正式本地观察收尾（2026-11-20）
本轮记忆 Demo 的 U1–U5 以当前任务 BUILD.json requirements 及其 RunStore 配置提交为权威；入口发现不是用户结果义务。observe 可登记 receipt-qualified entrypoint，Host 从已提交产物推导绑定、生产请求/响应引用和哈希，再由原 RootCheck 在观察前后核验。派生绑定属于 Host 元数据，不属于 Worker 业务源码。历史生成输入原样保留，旧 demo.json 发现约定由正式 completion 修订替代。
目标/验收归上层；Worker 选方法、Planner 协调；原地基授予权限和资源，自报不扩权。成功证据仍绑定当前候选、依赖、条件及 checker。已退出的未完成规划只有在无本地提案提交、无业务效果、无消费者且候选提交已核验时，才能在原权威锁内撤销迟到本地应用权；上游 UNKNOWN 和资源保留不结清。不能推广为忽略 Planner 或 UNKNOWN。
本轮正式 Root VERIFIED，整体证据由上轮真实生成和本轮零调用观察组成；未声称新改框架已重新经过真实 Provider。结果及适用边界见 reports/local-acceptance-closure-20261120-090238/REPORT.md。完整 Persona 不在此交付范围。


### Evidence-bound goal routing (2026-11-20)
The existing ProjectSession/GoalComposer remains the single goal organization entry. User requirements, permissions and independent acceptance stay authoritative. Live Gateway sessions require an operator-authorized `resource_and_effect_limits.model_routing` policy; absence raises HIGH_CAPABILITY_GOAL_AGENT_NOT_CONFIGURED before transport. A role name or Flash default is not proof of advanced capability.
Host derives standalone new-node IDs, unique requirement references and producer-Port read bindings from declared relationships. Ambiguous goals/ports and real read/write conflicts remain rejected. This does not choose an implementation DAG for the Agent. Static reads must exist; valid future producer bindings still require qualified commits before consumption.
RecordedCompletionClient reads existing RunStore requests, responses, failure events and linked billing records, selects a compatible authorized model and passes its actual ModelRoleConfig to the original Gateway. Routing evidence is stored beside the existing call, not in another score database. Complete schema failures can trigger a sourced stronger candidate; compiler, tool and transport errors do not automatically lower model quality. Missing business credit and language metadata remain unknown. Positive business-to-model scoring is not yet implemented.
Route/model changes use the existing exact resource revision authorization, retaining original ledger and UNKNOWN. A selected price above the ledger's current reservation basis blocks dispatch; per-model billing rates are not added by this change. Model switching cannot replay UNKNOWN requests. Native tool/media inputs remain unsupported in this text path. Qwen enabled thinking maps through text_wire and uses local schema validation; other unsupported reasoning modes reject before dispatch.
Bounded offline qualification and historical replay: D:/VeriArbor/reports/goal-agent-routing-20261120-1204/REPORT.md. Real advanced routing and upgrade remain NOT_VERIFIED: old windows expired and no confirmed authorized advanced model entry. Historical v0.1 acceptance is unchanged.


### 2026-11-20：真实目标模型与收据归因（限定验证）
原 ProjectSession / GoalComposer 使用已核实账户及价格的 qwen3.8-max，实际请求与响应保存在原 RunStore。上层 Agent 决定目标内部工作；用户要求和独立验收仍不可降低。Host 只规范化内部规划锚点的 root parent 表示，不把它变成业务依赖。
RecordedCompletionClient 从原生产收据、精确产物内容、当前 checker 和 GoalAcceptance 投影正向经验，只归因到已被实际观察的入口生产者，不向全部参与者广播 Root PASS。样本仍按任务类型和实际 model_id 限定；不保证跨任务迁移或模型别名内部版本不变。此轮真实历史正向证据影响下一次请求的证明是离线录制传输；没有实际业务 Worker 请求验证该正向路由。
同一已发送 Schema 下，收到明确反馈后仍重复相同非法编辑，才形成语义失败；遗漏约束的历史 Compiler 错误不倒扣模型分。Session 的两个无进展检查都委托同一路由升级资格判断，真正派发仍走原预算、Permit 和 Gateway。离线 Session 已验证实际 model_id 更换及独立观察；本轮没有自然发生的真实升级。
现有 submit_proposal 可执行已注册、仅 filesystem.read 且无依赖的效果核对节点；它仍经过原 Compiler/Admission/Permit/DAGRunner。不能借此修改目标、扩大效果、释放 UNKNOWN 或重放未知调用。revise-sources 保留逐产物核验的成功提交，拒绝无依据继承旧业务 PASS。
本轮真实 ACFV campaign 已执行，但缺 creator memory 且失败期间共享数据库变化，后续旧输入复用被正确阻断。Persona 未交付；SCC 派发被共享输入预留阻断。详见 D:/VeriArbor/reports/live-experience-20261120-125432/REPORT.md；这些限定证据不替代完整架构资格或产品验收。


## 骨架自适应三原则（2026-11-24）

本节把三类设计原则登记进骨架，不新增平行系统、管理器、调度器或第二套反馈。
职责归属与调整方案见 `reports/adaptive-skeleton-20261124/DECISION.md`。

### 局部检错、前馈、反馈与有界自修复
一个 Worker 在合法局部目标内自行发现错误、接收反馈、调整下一轮方法并继续，而不是
每次小错误都重调项目 Planner。归属现有：确定性检错（`normalization` / `gateway_client`
schema / `finish_reason.failure_origin`）、错误触发式前馈与局部反馈（`protocol/exchange.py`
的多轮 schema/admission/semantic-patch 修正）、`executors/llm.py::repair_worker_envelope`
（只修协议封套、保留业务动作）、`repair.py`/`repair_compiler.py`（修复契约与范围扩大）。
检错优先确定性程序；不因判断单个字段是否合法再买一次反思调用。正确成果（已提交效果、
候选、独立验证结果、当前证据）不因一次局部错误被无条件废弃。局部循环结束依据真实状态
（目标已满足 / 独立观察改善 / 有新合法方法 / 需扩大范围 / 资源不足 / 前提未变），
不得只用固定失败次数决定所有任务，但必须保持授权内有界。

### 动态注意力（在 Harness 层，非模型内部）

现有决策点提供根目标、当前验收和缺口、方法与资源边界。精简重复方法配置时，
保留当前目标与执行器身份，每个公开的详情引用均由同一 resolver 读取原配置。
执行结果成功只证明该次执行，方法适用范围与证据缺口仍由目标当前状态和可复核
证据决定。Agent 用已有工具准备验证资源，通过既有配置、Port、收据或反馈引用
关联实际消费者。适用结果随原有依赖或经验恢复。
注意力是 VeriArbor 按实际任务选择与组织信息的机制，落在 `protocol/adaptive_context.py`：
`ContextPacker.select()` 以确定性相关性排序（goal/error/dependency/experience 信号映射为
acceptance_links / contract_links / target_match / failure_relevance / recency / uniqueness /
duplication 权重）配合 tier A 硬保留，`AdaptiveContextEnvelope` 提供有源软预算，
`ContextReferenceResolver` 提供哈希绑定的分页取回。硬信息（当前必要用户目标、实际权限、
机器协议、正式接口、必要安全约束、真实资源条件、动作必需依赖）永不以低权重淘汰
（`ContextReferenceResolver.REQUIRED_FIELDS` + tier A）。注意力证据写入原请求/ContextPacker
记录与 RunStore，不新增注意力数据库。本轮使 `select()` 从"已定义未消费"变为真实接线。

### 项目自适应与递归自我改进（RSI）
骨架不变量（用户目标权威、Requirement、Block/Port、DAG、权限、Permit、预算、UNKNOWN、
Receipt、证据适用性、独立验收、正式历史）保持不变；可变的是工作策略与合法局部能力，
由 `application/project_strategy.py`（`working_strategy` / `evolution_request`）、
`agent/campaign.py`、`providers/routing.py`（证据边界选模与连续失败升级）与
`veriarbor/learning.py` 表达，不按项目名硬编码。策略改进须有真实评价依据、明确作用范围、
可追溯版本与回退能力。普通局部任务改进（§9.1）与项目策略改进（§9.2）已由现有局部反馈
与策略机制承担；"改进机制自身"的递归闭环（前一轮策略调整评价进一步改变后续调整依据，
§9.3）尚未接线，标记 `NOT_IMPLEMENTED`，不新增空壳。经验、普通重试或一次策略修改不得
宣称为已实现 RSI。

### 2026-11-25 Agent 自主执行与减法收敛（本轮）

选定正式 Agent 执行方式为**收敛现有 Worker（`cgkn/executors/llm.py::LLMExecutor`）为唯一
简单自主工具循环**，不把 OpenCode 嵌入为业务 Runtime（OpenCode 无法满足 §5.2 条件 2/3/7：
模型调用与效果不能纳入 VeriArbor 唯一预算/Gateway/ExecutionAuthority 权威）。OpenCode
仅作为工程维护者。普通内部动作（读合法文件、改 Block 内部实现、跑合法测试、修普通实现
错误）由 Worker 在同一 `execute()` 的 bounded 多轮循环内自主完成，不重调 Planner；VeriArbor
仅在目标/能力/Port/依赖/资源/效果/提交/独立验收/长期经验的真实边界介入。不新增 Runtime
Adapter、RSIManager、注意力/修复/策略管理器或平行执行体系。

本轮修正一个版本恢复缺口：上一轮 G9 真实续行为恢复冻结 Core 而把 `src/veriarbor/learning.py`
回退到冻结基线（移出 §9.3 递归 RSI 的 Core 四函数/数据类），导致 Host `context_adaptation.py`
在正式 Core 上 ImportError。本轮按快照恢复 `StrategyAdjustment`/`choose_adjustment_method`/
`apply_context_adjustment`/`evaluate_adjustment`，使 §9.3 的递归闭环在权威 Core 重新生效
（`choose_adjustment_method` 前次调整结果→下次方法；`apply_context_adjustment` 方法→有界参数；
`evaluate_adjustment` 独立结果→KEPT/REVERTED）。上文 §9.3 "尚未接线"的旧表述被本轮替代。
正常成功任务不触发 RSI；确定性纯函数，无反思调用。

职责表、准入逐条核对、A–H 与九步验收、G0–G9 目标板见
`reports/agent-runtime-convergence-20261125/DECISION.md` 与 `REPORT.md`。
复验：RSI 6/6、注意力 235/235、隔离 14/14、A–H 子集 19/19、六文件 325/325 通过。

## Project selection and execution binding

The FileRunStore project directory owns the atomic selection of the current
working Run for explicitly adopted projects. Existing goal configuration,
committed goal plan and ExecutionAuthority tree determine the current
structural revision. The inherited baseline carries structure contracts and
content-bound evidence references. It carries no admission for new effects.
A local writer needs the current Run plus the exact current proposal base.
Older references remain available under their original evidence identities.
