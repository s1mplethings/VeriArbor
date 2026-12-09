# VeriArbor development entry

VeriArbor provides the **project-native structure for adaptive, verifiable
research and development**. Each project owns its goals, capabilities,
implementation, feedback and evidence. Its research, assembly, replacement
and verification grow the project itself. Agents, models and runtimes are
replaceable resources that work from the project's current goal and capability
interfaces. The product definition, non-goals, responsibility ownership and
boundary judgment method live once in
[the project mission](docs/PROJECT_OVERVIEW_ZH.md#产品边界冻结2026-11-25). Read it
before changing product behavior.

After the local post16 delivery, shared framework development is frozen by
default. Ordinary research continues in each project's own instance. Reopen
framework work on user direction and scoped evidence of a shared authority,
reliability or material resource defect.

Read only what the task needs:

- Core protocol or authority: [frozen governance](docs/CORE_GOVERNANCE_V1.md).
- Capability proposal, quality or reuse: [contracts and skills](docs/CAPABILITY_GATES_AND_SKILLS.md).
- Current architecture and responsibility owners: [architecture](docs/ARCHITECTURE.md).
- Agent / Runtime / VeriArbor boundary: [Project Agent boundary](docs/PROJECT_AGENT_BOUNDARY.md).
- Current completion goals and stop conditions: [completion board](docs/COMPLETION_BOARD.md).
- A specific regression: its current test and relevant report. Reports are historical
  evidence, not a new authority; do not load every report into each task.

The installed CLI defaults to project Agent maintenance. Ordinary project
records and context use the existing project store. For independent continuation,
scoped reads, and in-progress records, use the [project Usage Skill](.agents/skills/veriarbor-usage/SKILL.md). The Agent judges scope,
testing and readiness. Actual production resource use is a cost to weigh against
progress and necessary quality. The Agent adjusts methods based on evidence
within the existing user requirements and budget authority.
Use the project goal, current gaps and valid capabilities to choose work. Improve
how you combine existing capabilities and native Runtime tools as results warrant.
When an existing capability's interface, inputs, conditions and authorization are
known, run it directly through its CLI or Runtime tool. Combine compatible checks
in one process and retain their actual outputs and failures. Use a small probe
when applicability is uncertain, and reserve model reasoning for unresolved work.
At settled phase boundaries, use the focused trees, capability interfaces and
evidence to decide whether the next phase can start in an independent native thread.
Keep methods worth inheriting in the existing project Work, feedback, capability
records or Skills. These choices belong to the Agent at the relevant scope.
Start each new decision from the current Work, constraints and relevant facts.
Keep active tool exchanges intact. Record useful results and evidence references
in the project, and let peers read feedback through their shared capability or
Work. Use the Runtime's context controls where available.
Update one stable record per fact or Work when its scope stays the same. Cite the
current record before revising shared state. Keep observations and hypotheses
distinct, and retain measurements, applicability, limits and the original evidence.
Formal execution and independent qualification use the
explicit strict interface described in the [integration guide](docs/VERIARBOR_USAGE_ZH.md).

## Product boundary rules (highest priority)

1. **What an Agent can do by itself, an Agent does by itself.** Ordinary work an
   Agent can do inside its legal scope with an existing Runtime, Skill, MCP or tool
   is not taken over, re-implemented, or step-prescribed by VeriArbor.
2. **An occasional Agent failure does not expand VeriArbor's responsibility.** First
   check tools, clear goals, real error visibility, action freedom, existing Runtime
   capability, applicable Skills/MCP and whether current VeriArbor mechanisms impose
   needless limits. Only real evidence that a problem is VeriArbor's core duty or a
   necessary reliability boundary justifies a harness change. Never turn "Agent failed
   at X" into "VeriArbor builds a mechanism to do X".
3. **In-place change is not unlimited module expansion.** Even inside an existing
   module, first ask whether the function belongs to VeriArbor at all; only then ask
   where it lives. Adding code-debug control inside a Planner, taking over all reads
   inside a ContextPacker, or forcing per-tool-call strategy evaluation inside a
   learning module is still out of scope regardless of placement.
4. **Safety and independent acceptance are never delegated ordinary work.** An Agent
   may run tests but cannot grant formal acceptance; may request resources but cannot
   raise budget; may use MCP but not gain unauthorized external effects; may change
   internal implementation but not break a formal public contract without
   coordination. These hard bounds stay with the deterministic authorities.

Use the three-question judgment before adding or extending any responsibility:
(a) can an Agent do it in scope → default to Agent; (b) is there a mature Runtime /
Skill / MCP / tool → reuse it; (c) only if neither, is it VeriArbor core value or a
necessary reliability boundary → minimal implementation in the existing owner.

Current local source, dirty changes and authenticated execution evidence take
precedence over a public commit or an old completion summary. Preserve existing
work. Verify what is wired before claiming behavior. Distinguish Core policy,
Host integration, offline fixtures and real Provider capability. Markdown is
explanatory; contracts and receipt-qualified state remain authoritative.

For substantive VeriArbor/Host maintenance, first record the change objective,
reason, owning design document, affected interfaces/invariants, retained or
replaced mechanism and a counterexample/check in the existing decision/report.
Then change code and verify conformance on its recorded source identity. See
ARCHITECTURE.md, "Development document authority". This rule does not impose
VeriArbor's engineering workflow on generated/customer projects.

Do not add a framework layer to solve a local bug. Do not add a BoundaryManager,
ScopeManager, ResponsibilityClassifier or a per-change boundary approval system.
Goal, permission or checker changes require the existing authorization path.

## Boundary maintenance

For changes to entry points, clients, formal stores, consumers or recovery, read
`.agents/skills/veriarbor-boundary-closure/SKILL.md`. Check shared authority paths
and their architecture regressions. Register new formal entries and prove
delegation. Use common dynamic request preparation; verify successful artifact
identities on reuse. Never silently fall back to LEGACY.
