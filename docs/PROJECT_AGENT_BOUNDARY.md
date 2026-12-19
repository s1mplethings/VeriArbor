# Project Agent Boundary

The formal responsibility boundary between the Project Agent, the Runtime and
VeriArbor. This file is the **current specification**, not a change log. Dated
sections, temporary recovery procedures and bug-fix records live in
[PROJECT_AGENT_BOUNDARY_HISTORY.md](PROJECT_AGENT_BOUNDARY_HISTORY.md) and the
existing report system; they are historical evidence, not current rules.

Product definition, non-goals, responsibility ownership and the boundary
judgment method are frozen in Core
`docs/PROJECT_OVERVIEW_ZH.md` (产品边界冻结). Architecture ownership lives in Core
`docs/ARCHITECTURE.md`.

## Default project work

The project owns its goals, capabilities, implementation, feedback and evidence.
An Agent working on its assigned goal chooses the information scope,
implementation, testing and readiness judgment. Installed `start`, `status`, `resume` and `record`
use the project's own FileRunStore. Read `status --full` directly for broad
or uncertain changes. Save only useful conclusions, goal or capability changes,
and feedback. Project records carry Agent attribution and no acceptance authority.
User permissions, resources and formal approvals remain effective.

The opt-in `veriarbor-codex --goal <ID>` launch binds ordinary work to a current
project goal and delivers the installed project-work instruction. The launcher
retains the named goal for the run, refreshes it at
native turn boundaries and can ask the Agent for a bounded reassessment before
stopping. It records the Agent's disposition and evidence. GoalAcceptance
continues to own independent acceptance. A desktop conversation outside this
entry relies on its project AGENTS.md and Usage Skill. A configured bounded
Provider request carries the same project-work instruction and the caller's
delegated objective. The caller owns further research and supplies the task
and goal to any hosted session or Runtime-managed child. Permissions continue
to come from existing authorization.

Native role subscriptions define what a role can discover. Indirect historical
feedback is available through the scoped inbox and exact evidence reads. Native
turns deliver explicitly requested records, recent decision-relevant feedback,
and linked feedback revised since the role's receipt. Unacknowledged delivered
feedback remains pending. At a context checkpoint, the role can settle its
findings and continue from the same scope, receipt and evidence in a fresh
Runtime thread. Store validation remains the signing boundary. A signed role
without a clock can correct a rejected proposal in the live thread. The
original proposal and the correction remain independently readable.

The execution permits, Planner, proposals and qualification described below
apply when using the explicit strict audit or governed execution interfaces.
Historical audit records can be read during ordinary work. See the
[project usage guide](VERIARBOR_USAGE_ZH.md#普通项目研发) for default commands.

## 1. Who does the work

The user sets the project goal and designates and authorizes a high-capability
Project Agent. The Agent attaches to that goal for the authorized work and owns
research, implementation,
method choices, experiment design and follow-through. It reads and edits project
code, inspects evidence and runs tools and tests using its available runtime. It may delegate bounded
tasks to auxiliary models, Workers or deterministic tools. Give each delegated
Agent the applicable goal reference and task scope. A Worker gets the
task, applicable evidence, tool contract and effect scope. It need not discover
or direct the entire project.

In the current SCC collaboration, the user-designated Project Agent is the
interactive Codex session. It can research and implement SCC directly. A
session may also temporarily perform framework development when concrete
evidence identifies a shared Harness defect. Record the reason in the existing
working record and return to project work after verification. Neither
responsibility grants new permissions, resources or acceptance authority.
Auxiliary API calls, interactive work and tool executions are recorded as
their actual sources. Automatic invocation of a particular interactive Agent
requires separate integration and call evidence.

## 2. What the Runtime owns

The Runtime supplies the generic working capabilities the Agent uses: file
read/edit, command execution, session and context management, tool / Skill / MCP
access, and sub-agent organization. VeriArbor reuses a mature Runtime or an
existing simple executor and does not re-implement any of these.

## 3. What VeriArbor owns

An optional requirement `objective` identifies `outcome` or `process`.
Process requirements describe verifiable properties of the method. A project
defines their scope, success criteria and checks in the existing contracts.
For example, the project can require unchanged method and configuration
identities across independent inputs and specify which positive cases must
exercise the method. A Checker can omit a requirement observation when evidence
is insufficient. Goal-driven Checker receipts retain each classified
requirement's result alongside the aggregate goal verdict. A process goal needs
applicable method evidence when its subjects change.

Optional `objective_weights` provides both fractions with a sum of one.
`goal_objective_weights` can override this setting by goal ID, with each child
inheriting its nearest configured ancestor or the project default. A requirement
shared by multiple branches uses the highest applicable priority among its
most specific owners. Unclassified requirements retain their existing priority.
Use the ordinary authorized `revise` command to change weights by stage. The
revision retains requirement and Checker identities when only priorities change.
Decision context and `status --audit --agent-context` expose open requirements with
their priority and exact Checker evidence when available. Required criteria
continue to apply at any priority, including zero.

VeriArbor maintains what an Agent's short-term working loop does not, and only
that: user goals and required outcomes (Sunlight tree / GoalAcceptance),
capability accumulation and Block/Port contracts, real dependency and change
propagation, artifact identity and receipt-qualified reuse, independent formal
acceptance, long-term experience and error attribution (蛀虫), cross-task model
selection, and meaningful recursive strategy improvement. Ordinary internal
work is not turned into capability nodes.

## 4. Ordinary actions the Agent performs autonomously

The Agent decides whether existing evidence supports its next project decision.
It can reuse the current method, compare alternatives, or obtain suitable test
inputs within scope. Retain the question, input identity, review source,
observed result and applicable conditions when evidence affects a decision.
Start with existing tools for one-off work. Strengthen a capability when a
recurring gap affects delivery, and return to delivery once evidence supports
the decision. Ordinary sampling and annotation preparation belong to the Agent.

At a project strategy decision, compare the expected remaining effort to reach
the accepted goal. Include implementation, execution, validation, future
rework and ongoing human effort. Measured attempt costs and outcomes inform
this estimate. Keep useful existing artifacts and consider a bounded trial
when it can resolve uncertainty about a more effective route. The authorization
and acceptance owners still decide effects and formal results. At the same goal,
persistent evidence can justify reconsidering the method, evidence source,
sequence or task decomposition. Narrow the search when a useful test supports
a decision. Earlier applicable observations support comparison. The latest
admissible observation remains authoritative for the current verdict.

Attempt evaluations can retain a useful part of a rejected or superseded
method. The normal feedback view offers earlier advisory lessons with their
receipt identities, and the context resolver can deliver larger material.
Use source, applicability and counterexamples to decide what survives. Check
proposed combinations through their real downstream consumers and retain
independent acceptance for delivery.

Reading legal files, editing a Block's internal implementation, running legal
tests, fixing ordinary implementation errors, choosing existing legal tools,
changing internal work order, continuing incomplete local work, and using
Skills / MCP within authorization — none of these re-invoke the Planner,
TreeEdit, global Admission, strategy selection or an upper-model confirmation.
A Worker completes these inside one bounded multi-round `execute()` loop
(default four rounds, stopping after two identical read-only rounds) and its
protocol-envelope repair (`repair_worker_envelope`) fills only non-business
fields while preserving business actions.

## 5. Real changes that require VeriArbor coordination

A real change to user goals; creating, replacing or composing a formal
capability; an incompatible change to a Block/Port public behavior; coordinating
another real capability dependency; widening permissions or resources; an
uncertain external effect; formal publish or submission of artifacts; independent
verification of a goal; a real result that forms long-term experience; a real
block outside the current legal scope.

## 6. Hard boundaries the Agent cannot change by itself

- **Budget and provider calls**: the single Gateway ledger with atomic
  `reserve_call` reservation and conservative UNKNOWN retention. An Agent may
  request resources but cannot raise budget.
- **Effects**: `BoundedFileActions`, `writable_path` and `guard_effect` scope
  (`PERSISTENT_ARTIFACT_WRITE` / `PROVIDER_CALL` / `local_process`). An Agent may
  use MCP but not gain unauthorized external effects.
- **Independent acceptance**: `GoalAcceptance` and Root observation decide
  outcomes; an Agent may run tests but cannot grant itself formal acceptance.
- **Contracts**: an Agent may change internal implementation but not break a
  formal public contract without coordination and re-admission.
- **Deterministic identity**: hash, path identity, Receipt and ledger data are
  program-computed, never model-authored.

## 7. How tasks, capabilities, results and evidence are exchanged

```
Project Agent -> ProjectProposal -> Admission -> TreeEdit -> CapabilityTree
             -> ExecutionDAG -> bounded Executor -> FileRunStore
             -> independent Checker -> feedback
```

Results are receipt-qualified and version-bound; `FileRunStore` / `RunStore` is
the single state authority; `DAGRunner`, `GoalAcceptance` and the provider budget
ledger are the single execution, acceptance and resource authorities. There is no
second planner, runtime, state store, budget ledger or acceptance authority.

## Current entry points

- Goal-driven main path: `cgkn/application/goal_driven.py` (session builder) and
  `cgkn/agent/project_loop.py` (`ProjectSession`).
- Read the current configuration, GoalAcceptance view and receipt-qualified
  node results from the existing RunStore. Inspect the current committed tree,
  its requirements and dependencies before submitting a change.
- The generic goal-driven CLI exposes `status --audit --agent-context --config FILE`
  for an external Project Agent. It reads the committed configuration and tree,
  current acceptance, validated result packets and existing feedback. It
  returns a configuration-bound proposal base. A configured new local run can
  be initialized with `preflight --audit --local` and `start --audit --local`. Both check the
  same startup prerequisites. Set `inputs_and_workspace.workspace_mode` to
  `existing` to adopt an existing local product directory and a fresh run root.
  Adoption retains product files in place. Seed copies use the new-workspace
  route. Managed input copies require an unused `inputs` directory.
- The generic CLI accepts `resume --audit --config FILE --proposal PACKET --source NAME`.
  The packet contains the current base and a public proposal. It delegates to
  `ProjectSession.submit_proposal`, holds the existing governance boundaries,
  and uses the local session assembly with Provider dispatch disabled. The
  initial base is empty-tree only for an initialized configuration with an
  untouched execution authority. Existing runs preserve their original ledger,
  unresolved effects and checker. The Core usage Skill and external project
  template document these operations.
- A managed local `start --audit --local --next-run` can bind the exact Host delta
  in the existing approval's `source_changes` field. Agent status publishes
  that comparison. ProjectSession verifies the current base, Core and checker
  files, and binds the existing root observer to the new runtime through
  GoalAcceptance before publishing Head. A fresh registered observation
  establishes current applicability. Result references retain their original
  Run, Port and receipt validation. The provenance-governed path keeps its
  own contract revision rules.
  One-shot graph/Admission rejections return the current failure and evidence
  reference. A settled batch with incomplete acceptance reports that outcome.
  The composer derives current requirement bindings for the authorized retry
  closure from the final graph. Existing Admission and Permit checks still
  enforce input identity, compatibility, effects and independent acceptance.
- The external status projection includes the exact current `goal_plan`.
  The configuration-bound base binds its identity. Submit isolated
  `goal_plan` changes with an empty `edits` array. The existing
  `GoalAcceptance` owner checks and commits the plan, including from a cold
  empty tree. `GOAL_PLAN_COMMITTED` leaves execution to a separate proposal
  and carries no independent verdict.
- GoalComposer and the delegated Worker receive role-sized usage guidance in
  their existing `project_context`. The current requirements, artifacts,
  read scope and Checker evidence are attached by the same handoff owners as
  before. The existing public context resolver and declared reads supply
  additional details when needed.
- In a committed Worker scope, `related_task_feedback` carries receipt-bound
  observations from the current node, its structural owners and dependencies.
  It includes up to three current attempts and three earlier advisory
  experiences. Advisory excerpts identify their exact revision and have no
  acceptance authority. The handoff uses the actual execution Run, including
  receipt-qualified predecessor results with their original Run identity.
- A full, SHA-256-bound context document with `feedback_link: true` may contain
  a JSON object with `kind: "VeriArborTaskFeedbackLink"`, `run_id` and the exact
  TaskFeedback `identity`. Use the existing task, requirement and role scopes
  to place one link where the observation is relevant. Each applicable handoff
  resolves the current advisory revision from the same project execution
  lineage. The link supplies information without adding an execution edge.
- With a successor Campaign Run, `status --audit --agent-context` follows the existing
  authenticated lineage and shows the current graph and original receipt
  references. The projection returns `campaign_root_run_id` and a null
  `proposal_base`. Continue writes through the configured Campaign entry.
- Submit a prepared decision with `ProjectSession.submit_proposal` using the
  current `proposal_base`. SCC exposes it through
  `python -m acfv.scc agent --resume --audit --continuation-scope … --proposal …` with
  the existing scope and authorization arguments. A prepared proposal uses
  the same compiler, admission, DAG, effects and independent Checker as a
  model-proposed edit. Source identifies the origin for audit. The contents
  and existing authority determine permission.

- Compare against the Root and current requirements even when a node succeeded.
  Use the existing feedback and evidence references to record method limitations
  and coverage gaps. A projected method configuration retains its goal and
  executor. Its detail reference resolves to the exact admitted configuration.
- Use the existing requirement and source revision entry points for changes
  to their committed identities. An adopted method must reach its production
  consumer and the current deliverable must have applicable Checker evidence.
- Local experiments may run in the Agent's development tools. Record author,
  inputs, method and outputs. Importing their evidence requires verifying its
  provenance and applicability. Formal execution records what the authorized
  executor actually ran. Never backfill a dispatch it did not perform.
- Ask the user about consequential unresolved product requirements, authority
  or genuinely missing access. The Agent handles reversible implementation
  and test choices in scope. Formal acceptance belongs to the registered
  independent Checker and GoalAcceptance.
- Project qualification requires admitted work, actual applicable execution
  and independent observations of the same current deliverable. A provider
  name, a successful fetch or a local experiment alone supplies only its own
  evidence.
- Historical dated record: [PROJECT_AGENT_BOUNDARY_HISTORY.md](PROJECT_AGENT_BOUNDARY_HISTORY.md).

## 项目结构的正式变更

结构组使用空的 `capability_ref`，声明组目标与关联要求，通过 `parent_id` 组织子节点。
结构组没有执行依赖或叶执行契约；实际子叶各自通过准入，声明自己的执行依赖及效果。

受管的 `local.component@1` Block 可以通过 `parent_id` 组织内部能力，并继续发布原
Port。可先执行新的内部生产者，再经已批准的独立兼容观察重绑外层输入；只有正式
Port 绑定和依赖会编译为执行边。可执行外层的交付和必需子能力均须有有效回执，显式
关联的 Goal 继续由原 Checker 评价。后继 Campaign 在依赖可用后安装该外层的执行契约。

自 2026-11-29 起，已验证且停稳的本地组件生产者可通过正式提案为既有消费者重绑。项目方确认兼容测试及观察范围。Host 核对两侧生产和测试回执、当前 Port 及上下游依赖，并在图提交时重新核对。由当前运行和 Checker 判断新资格。独立提交可退役已执行、没有正式保留引用及未解决效果的可选叶。重新采用经过现有准入和执行，历史始终保留。

## 本地优先续行的反馈接线

Host 的正式验收记录已保存逐要求观察。真实 R12 回执把失败角色放在 Checker 的逐要求 observations 内，oracle 顶层 reason 只给出失败总述。旧投影仅保留总述和要求标识，逐要求原因和可读取证据入口缺失。变更限定在现有 GoalComposer 和测试。每个明确失败的要求投影一条有界原因，保留当前回执身份和工具可读引用。继续使用已有 GoalAcceptance 和 ContextPacker，投影不提升证据权威、不改变方式许可或预算。直接反例用实际 Checker 输出嵌套原因，并在新 Session 读取相同 Run。

## Advisory link revisions and compact handoff

For an existing project use the ordinary authorized `revise` with an exact
`requirement_revision.parent_config_identity` and its existing authorization
reference. A revision containing only `context_documents` feedback links may
add, retarget, or remove an optional full-mode link without revising a
Requirement. A new or changed link targets a current Requirement or an admitted
task and binds the exact pointer bytes and an existing same-project lineage
attempt. Required documents and execution inputs follow their existing rules.
The link is authenticated again when delivered to a receiver. A link file
inside an observed workspace remains subject to the ordinary content checks.

An advisory can keep its original `evidence_refs` and include
`supporting_feedback` entries with `run_id`, `identity`, `receipt_sha256` and
`relation` (`supports`, `limits`, `contradicts`, or `supplements`). These refer
to independently verifiable historical attempts. The labels are an Agent
interpretation; the feedback revision has no acceptance authority.

Use `status --audit --agent-context --compact` for project-wide navigation. When the
task is known, use `--focus KIND:ID`, repeat it to widen, and use `--since`
with a caller-held scoped snapshot to retrieve changes. The scoped view
preserves hard Requirements, scope, goal ancestry, declared dependencies,
consumer summaries, current receipts and the configuration-bound proposal
base. `--evidence` verifies exact cited bytes in the current project execution
lineage. Use `--agent-context` for complete GoalPlan, observations and Block
configs. These status modes use the existing execution and acceptance authority.
The status feedback view includes applicable agent-role advisory links with
their declared scope and source references. A selected optional link that
cannot resolve to authenticated evidence produces `link_diagnostics` in the
status feedback or in the Worker handoff. The invalid evidence is omitted and
other materials remain available. Required inputs retain their validation.

The configuration file anchors relative workspace, run, checker, and source
input locations. Product paths and declared context documents remain
workspace-relative. New Project Sessions use the structured current handoff
without materializing a default project document and keep telemetry in JSON.
Explicit project documents remain selectable, and legacy owned projections
retain their compatibility behavior without overwriting manually edited text.
Within one acceptance subject read, overlapping files and directories share the
same content digests. Later reads refresh those digests from the workspace.
Local preparation, start and explicit proposal submission accept a zero Provider
allocation and empty egress scope. A local Session uses the supplied proposal
and has no model planning scope.

## Project-owned continuation

An explicitly adopted Project resolves its current work through FileRunStore's
project selection. `status --audit --agent-context` exposes the current revision and
proposal base. The existing local start entry supports owner-approved adoption
and a new local Run from the exact approved base. Existing formal writes still
go through ProjectSession. A stale Run and stale prepared proposal fail before
the Session starts effects. Campaign can organize a sequence within this
structure. Its structural handoff uses a bound snapshot and inherited evidence,
without granting authority to run the inherited nodes.
