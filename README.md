# VeriArbor

**A harness that strengthens an existing Agent's long-term working ability.**

[产品边界与项目简介](docs/PROJECT_OVERVIEW_ZH.md) ·
[Architecture](docs/ARCHITECTURE.md) ·
[Experimental API](docs/PUBLIC_API.md)

VeriArbor is a **harness** — adaptive, growable and verifiable — not a general
Agent, a new coding Agent, or a control framework. Under bounded resources it
lets an Agent keep producing verifiable correct results through goal management,
capability accumulation, contract isolation, result reuse, independent
acceptance and long-term learning.

与普通 Agent 的区别：VeriArbor 不代替 Agent 决定每一步如何工作，而是在必要可靠性
边界内增强 Agent 的长期工作能力 —— 维护用户目标、能力契约、成果身份、独立验收与
长期经验，把读取、编辑、执行、测试、调试、方法选择等普通工作留给 Agent 及成熟
Runtime / Skill / MCP / 工具。

**VeriArbor 明确不做什么**：通用代码编辑器、终端执行框架、文件操作系统、Agent Loop、
代码调试系统、任务计划生成器、Skill / MCP / 工具 / 子 Agent 管理平台、上下文压缩系统、
反思 Agent、模型输出修复框架、每次普通行动的策略评价、以及仅为展示架构能力的控制流程。
完整产品定义、Non-goals、职责所有权与边界判断方法见
[产品边界冻结](docs/PROJECT_OVERVIEW_ZH.md#产品边界冻结2026-11-25)。

The current public package is the pure Python policy foundation: certified Block
substitution, explicit Port/Effect contracts, local verification policy and
deterministic verification deduplication. It is not an executor; the Host owns
planning, execution, durable state, provider calls, accounting and external
effects. Full capability growth and production-driven model selection remain
integration goals, not demonstrated end-to-end benefits of this release.

- 中文完整项目简介: [docs/PROJECT_OVERVIEW_ZH.md](docs/PROJECT_OVERVIEW_ZH.md)
- Known failures: [docs/KNOWN_FAILURES.md](docs/KNOWN_FAILURES.md)

## Project direction

The long-term goal connects three parts of the same project lifecycle:

| Direction | Intended behavior |
|---|---|
| Capability growth | Discover gaps, construct or compose capabilities, and replace, prune, or reuse them as requirements change. Growth is measured by useful capability, not by node count. |
| Task-aware model selection | Choose models or existing tools using task requirements, language, model version, uncertainty, and the full cost of acceptable delivery, including verification and repair. |
| Evidence-guided correction | Use producer-consumer checks and independent acceptance to detect drift, identify affected work, and preserve only results whose evidence remains applicable. |

The capability tree expresses goals and decomposition. Execution dependencies
may form a DAG, and shared capabilities can serve several branches. The design
centers on replaceable leaf Blocks with explicit inputs, outputs, and effects;
a stable interface shape alone does not establish unchanged behavior.

Each real production task should primarily produce a useful deliverable. Normal
validation, bounded repair, and recovery remain part of that task. Learning from
production must retain failed attempts and uncertainty; observing one model
does not establish how an unselected model would have performed.

The intended optimization target is total acceptable-delivery cost. Cross-model
agreement is a review signal, not a substitute for business acceptance. Useful
capabilities should accumulate without allowing unnecessary branches, stale
evidence, or repeated model calls to accumulate with them.

For the complete motivation, lifecycle, examples, current implementation boundary,
and research roadmap, read the
[Chinese project overview](docs/PROJECT_OVERVIEW_ZH.md).

## What is in this repository

- `src/veriarbor/` — the pure policy library, standard library only. It does not
  execute or authenticate checks; the Host owns planning, execution, durable
  state, provider calls, accounting and external effects. See
  [Architecture](docs/ARCHITECTURE.md) and [Certified substitution](docs/SUBSTITUTION.md).
- `tests/` — library unit, property, and integration tests.
- `apps/promotion_studio/` — a standalone application, independent of the
  VeriArbor library and the private host repository. It does not import
  `veriarbor` and uses the standard library at runtime.
- `docs/` — architecture, API limits, and known failures.

## Quick start: library

```powershell
python -m venv .venv
.\.venv\Scripts\python.exe -m pip install -e .
.\.venv\Scripts\python.exe -m unittest discover -s tests -v
```

Python 3.11+ is required. A clean install uses only the standard library at
runtime.

## Quick start: Promotion Studio

```powershell
cd apps\promotion_studio
python -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
.\.venv\Scripts\python.exe -m pip install -r requirements-dev.txt
.\start.ps1
```

Then open <http://127.0.0.1:8080/>. The GUI binds to loopback by default and
uses an independent local data directory.

For the local simulated publishing platform, scheduler worker, Bluesky
configuration, and safety defaults, see
[apps/promotion_studio/README.md](apps/promotion_studio/README.md).

## Status and boundaries

- The current public VeriArbor package is the pure policy library; the Host
  (`F:/CGKN-LeanLoop-V1-20261101`) owns execution, state, provider calls and
  acceptance. The Host scheduling path makes no production retest-reduction claim.
- Promotion Studio is an offline-tested standalone app; its Bluesky live posting
  is not verified.
- Formal trust anchor and independent signing are not deployed; the existing
  security hold remains in place.
- Known fixture failures are documented in [docs/KNOWN_FAILURES.md](docs/KNOWN_FAILURES.md).

## License

The VeriArbor library is released under the repository [MIT License](LICENSE).
Promotion Studio has a separate [license and provenance
notice](apps/promotion_studio/LICENSE); no third-party runtime code or assets
are bundled. See [THIRD_PARTY_NOTICES.md](THIRD_PARTY_NOTICES.md).


## Implementation boundary

The current source adds governed execution contracts, capability gates, portable
component packages and cross-project Skill requalification. Core remains the
policy library; the Host owns execution, state, Provider calls and acceptance.
See [capability and Skill contracts](docs/CAPABILITY_GATES_AND_SKILLS.md) and
[Core governance](docs/CORE_GOVERNANCE_V1.md). Historical release results do not
qualify a newer source revision unless its current tests and receipts do.

## Using VeriArbor in a project

For an external Project Agent, start with the [usage Skill](.agents/skills/veriarbor-usage/SKILL.md),
the [project integration guide](docs/VERIARBOR_USAGE_ZH.md), and the [AGENTS.md snippet](docs/templates/VERIARBOR_AGENTS.md).

