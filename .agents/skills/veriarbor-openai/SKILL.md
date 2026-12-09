---
name: veriarbor-openai
description: Delegate ordinary project research to OpenAI Responses or managed Agents sessions using the existing project context and explicit API budget.
---

# OpenAI API delegation for a VeriArbor project

Use `veriarbor-openai models` and `veriarbor-openai --help` from the same
installed environment as `python -m veriarbor`. The checkout launcher
`python tools/openai_agent.py` delegates to that entry. The tool uses the process
`OPENAI_API_KEY`, with Windows user environment lookup when it was not inherited.

The project owns the goal, capability and evidence that the delegation uses.
The Provider supplies replaceable research and execution capacity. Return useful
results to the related capability or goal as part of the project work.
Choose the native Runtime or Provider according to the work. Measure its input handling
separately from native session compaction or continuation. Decide whether
delegation pays for itself, which available model to use, and
how many branches to start. Consult the actual project experience and usage
with `status --focus node:<ID> --resources`. Compare task outcomes and usage
from comparable previous work before choosing a model. Use a fresh project
configuration's scoped status for each project. The model and concurrency are
supplied by the calling Agent.

## Context and feedback

For a delegated research decision, use `responses --config <project-config> --goal <ID>`
with the UTF-8 task and applicable observations on stdin. Use the bare ID of an
existing goal within the delegated authority. The adapter reads the current
Project Head, the bound goal and its active ancestry on a fresh request. Keep
the same binding for decisions within that delegation. A bound decision without
focus receives discovery context. A focused decision receives the current use
view, with ports, limits and applicable evidence. Select attention with `--focus goal:<ID>`,
`--focus node:<ID>` or a linked Work pointer. The caller retains its own
permissions and decides whether to issue another request. Use `--full` for complete
current state, `--resources` to resolve selected usage evidence, or omit
`--config` and supply authorized excerpts when only certain fields may leave
the project. Check the local status before sending sensitive material. Remote
sessions have no automatic access to the Store. Record useful findings and
usage references with `record`. A peer can write feedback keyed to the receiving
capability. The recipient reads it in its next scoped decision. Use `--audit`
when formal evidence is required.

Read the selected artifact or original observation when you need more detail.
Historical Work text is available from local `status --full --evidence`.
Keep measurements and their conditions together.
Ordinary status and Provider decisions use the same feedback applicability.
Focused dependencies expose their interface, revision, limits and evidence.
Feedback pinned with `applies_to` follows the applicable capability revision.
Use `decision_relevant` for a resolved observation whose counterexample remains
necessary. Before revising shared structure, use the current `ref` as `base_ref`.

## Bounded text Responses

Set these existing Provider budget variables in the invoking environment. Use
one isolated ledger per authorized run and share it across concurrent calls.
All callers sharing a ledger must use the same authorized limits. Confirm
published rates for the selected model, service tier and context size.

- `CGKN_PROVIDER_BUDGET_LEDGER` — path in the project's approved evidence location.
- `CGKN_PROVIDER_MAX_API_CALLS`, `CGKN_PROVIDER_MAX_INPUT_TOKENS`, `CGKN_PROVIDER_MAX_OUTPUT_TOKENS` and `CGKN_PROVIDER_MAX_ESTIMATED_COST` — approved cumulative limits.
- `CGKN_PROVIDER_INPUT_COST_PER_MILLION` and `CGKN_PROVIDER_OUTPUT_COST_PER_MILLION` — verified USD rates for the request. Use the higher applicable input rate for conservative reservation.

```powershell
Get-Content -Raw -Encoding utf8 task.txt |
  veriarbor-openai responses --project <project-id> --config <path> --goal <goal-id> --model <model> --max-output 192
```

Pin the model snapshot reported by inventory when exact model identity is
required. A returned alias can resolve to a dated model even when the receipt
records a completed response, and the CLI then exits nonzero on the binding
check. Read the receipt before deciding whether any retry is needed.

Set the Windows pipeline output encoding to UTF-8. Independent calls can run concurrently from
the invoking Agent and share the same ledger. This path sends one text-only
request with a server-side output token limit. The ledger uses the exact wire
UTF-8 bytes plus framing allowance for input reservation. Rates must cover any
applicable long-context tier and cache writes. `--evidence-dir <existing-dir>`
retains exact POST bodies and response receipts and enables the ledger's durable
response archive. Use an authorized local directory. Provider usage, estimated
pricing and verified billed totals have different sources.

For caller-owned local functions, the installed Python adapter
`cgkn.providers.openai_agent` provides `prepare_responses(args, prompt,
instructions=..., tools=...)`, `send_bounded_response(key, args, body)`,
`response_function_calls(body, receipt)` and `continue_responses(body, receipt,
outputs)`. `args` uses the Responses command's fields. The caller supplies tool
schemas and executes only its authorized functions. `outputs` maps each pending
call ID to a JSON-serializable result. Keep the exact body and receipt while a
function chain is active. When work moves to its next decision, record the useful
findings and call `prepare_responses` again with the new task. No model summary
call or previous-response link is required.

## Hosted work

Managed session startup includes the installed project-work instruction.
Supply the assigned goal, applicable requirements, scope and approved evidence
in the task. The managed service controls its session history and child input.

Use these paths only when the user has authorized the applicable variable
spend. `--accept-provider-spend-risk` records that choice at invocation.
Managed `--budget-cents` is best effort and can be exceeded. Responses
`--subagents` limits simultaneous subagents across the tree, with no documented
total spawning cap. Use fixed-budget text mode when the authorization requires
a reliable cap.

- `start --model <model> --budget-cents <cents> --accept-provider-spend-risk` starts a separate managed session using the task on stdin. Add `--subagents <n>` for native delegation and `--hosted` for an OpenAI-hosted execution environment. Without it, the task is text-only.
- `status <session>`, `items <session>`, `turns <session>` and `subagents <session>` read provider state. Use `--subagent <id>` with `items` or `turns` for a branch. Retain the session ID and read until the expected turn terminates. Follow `has_more` with `--after` and the last ID.
- `send <session> --submission <unique-id> --accept-provider-spend-risk` takes text on stdin. It steers an active session or starts a follow-up in an idle session. Reuse that submission ID and the same input when retrying an ambiguous message. Inspect sessions and items before repeating an ambiguous start.
- `cancel <session>` stops the current managed turn cooperatively.
- `responses ... --subagents <n> --accept-provider-spend-risk` enables native Responses Beta delegation. Select a supported model. Inspect `multi_agent_call` output for actual delegation and messaging.

For an active 蛀虫, assign one managed subagent to seek counterexamples and
share findings with the coordinator while other subagents work. Across
independent sessions, the main Agent can read available items and relay
provenance and evidence with `send`. Save applicable conclusions through the
existing project feedback path.

Use response/turn IDs, the returned model, token breakdown and request wall
time when recording evidence. Managed session `usage` and spend readings are
best-effort and may arrive late. Per-request wall time for session creation
measures the HTTP operation. Use turn events/items for actual task duration.

References:
[Agents sessions](https://developers.openai.com/api/docs/guides/agents-api/sessions) ·
[Session budgets](https://developers.openai.com/api/docs/guides/agents-api/sessions/manage) ·
[Responses Multi-agent](https://developers.openai.com/api/docs/guides/responses-multi-agent)
