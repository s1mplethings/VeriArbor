from __future__ import annotations

import pathlib
import json
import time
from typing import Any, Mapping

from cgkn.execution import BlockExecutionRequest, BlockExecutionResult, BlockStatus, ExecutionError, ExecutionErrorCode
from cgkn.execution.contracts import utc_now
from cgkn.providers import CompletionClient, ModelRoleConfig, parse_json_object

from .protocol import ExecutorDescriptor


from cgkn.execution.file_actions import (
    ALLOWED_ACTIONS, PROTECTED_PARTS, ProposalError, BoundedFileActions)

from cgkn.execution.file_actions import (
    WORKER_SCHEMA, WORKER_ENVELOPE_FIELDS, validate_worker_proposal, scoped_worker_schema)


# Agent-only context-fetch fields. A Worker never carries these; a Worker reads
# bounded source through its own read_file action. They may leak into a Worker
# proposal when the model confuses the Planner's context-fetch envelope with the
# Worker proposal envelope, so the repair strips them deterministically instead
# of treating a semantically-empty fetch as a business action.
AGENT_ONLY_ENVELOPE_FIELDS = frozenset({"context_operation", "ref", "reason"})


def repair_worker_envelope(value: Mapping[str, Any], node_id: str) -> tuple[dict[str, Any], list[str]]:
    """Repair only the protocol envelope, never the business actions.

    The gateway can reject a semantically valid proposal because it omitted
    non-business metadata. Fill only those fields, record exactly what was
    filled, and leave actions untouched. A missing ``actions`` array is not
    repairable here. Agent-only context-fetch fields are stripped (not treated
    as business actions); the Worker reads bounded source via ``read_file``.
    """
    required = list(WORKER_ENVELOPE_FIELDS)
    repaired = dict(value)
    for name in AGENT_ONLY_ENVELOPE_FIELDS:
        repaired.pop(name, None)
    missing = [name for name in required if name not in repaired]
    if not isinstance(repaired.get("actions"), list):
        missing.append("actions")
    write_paths = []
    actions = repaired.get("actions")
    if isinstance(actions, list):
        write_paths = [str(item.get("path")) for item in actions
                       if isinstance(item, Mapping) and item.get("action") in {"write_file", "patch_file"}]
    defaults = {
        "schema_version": "1.0",
        "node_id": node_id,
        "summary": "protocol repair: worker omitted a non-business envelope field",
        "expected_outputs": write_paths,
        "confidence": 0.5,
        "needs_escalation": False,
        "escalation_reason": "",
    }
    for name in missing:
        if name == "actions":
            continue
        repaired[name] = defaults[name]
    return repaired, missing


def _content_byte_len(action: Mapping[str, Any]) -> int:
    """UTF-8 size of a candidate action's payload, incl. line-array content."""
    content = action.get("content")
    if isinstance(content, list):
        return sum(len(str(line).encode("utf-8")) for line in content)
    return len(str(content if content is not None else action.get("replace", "")).encode("utf-8"))


def _missing_envelope_fields(completed: Mapping[str, Any]) -> list[str]:
    raw = completed.get("output_text") or (completed.get("cgkn_raw_defer") or {}).get("raw_text")
    if not raw:
        return []
    try:
        value = parse_json_object(raw)
    except Exception:
        return []
    if not isinstance(value, Mapping):
        return []
    return [name for name in WORKER_ENVELOPE_FIELDS if name not in value]


def plan_bounded_patches(actions, root, policy):
    """Pure preflight; no effects until every patch satisfies the frozen policy."""
    import difflib, hashlib, io, re
    if not isinstance(policy, Mapping) or policy.get('mode') != 'patch_only':
        raise ProposalError('INVALID_PATCH_POLICY')
    specs = policy.get('files', {})
    if not isinstance(specs, Mapping) or not specs:
        raise ProposalError('INVALID_PATCH_POLICY')
    planned = {}; receipts = []
    for action in actions:
        if action['action'] in {'read_file', 'list_files'}:
            continue
        name = BoundedFileActions(root)._path(action['path']).relative_to(root).as_posix()
        if action['action'] != 'patch_file' or name not in specs:
            raise ProposalError('PATCH_SCOPE_EXCEEDED: only authorized patch_file actions')
        planned.setdefault(name, []).append(action)
    if not planned:
        raise ProposalError('NO_IMPLEMENTATION_DELTA: no patch actions')
    outputs = {}
    for name, patches in planned.items():
        raw = (root / name).read_bytes(); original = raw.decode('utf8')
        before_hash = hashlib.sha256(raw).hexdigest(); spec = specs[name]
        if before_hash != spec.get('source_sha256'):
            raise ProposalError('OBJECT_VERSION_MISMATCH: patch policy source changed')
        # Universal-newline view matches read_file; map every character back to
        # original bytes so an exact patch cannot rewrite unrelated line endings.
        normalized = []; offsets = []; position = 0
        for match in re.finditer(r'\r\n|\r|\n|[^\r\n]', original):
            offsets.append(match.start())
            normalized.append('\n' if match.group() in {'\r\n','\r','\n'} else match.group())
        offsets.append(len(original)); text = ''.join(normalized)
        ranges = spec.get('ranges', [])
        if not ranges or any(not isinstance(r, (list,tuple)) or len(r)!=2
                or any(type(x) is not int for x in r) or not 0<=r[0]<r[1]<=len(text) for r in ranges):
            raise ProposalError('INVALID_PATCH_POLICY: source-bound character ranges required')
        changes = []
        for action in patches:
            find = io.StringIO(action['find'], newline=None).read()
            replacement = io.StringIO(action['replace'], newline=None).read()
            anchor_limit = spec.get('max_anchor_chars')
            if anchor_limit is not None:
                if type(anchor_limit) is not int or anchor_limit <= 0:
                    raise ProposalError('INVALID_PATCH_POLICY: positive anchor limit required')
                if len(find) > anchor_limit:
                    raise ProposalError('PATCH_SCOPE_EXCEEDED: anchor length budget exceeded')
            if not find or text.count(find) != 1:
                raise ProposalError('PATCH_SCOPE_EXCEEDED: ambiguous patch anchor')
            start = text.index(find); end = start + len(find)
            if not any(a<=start and end<=b for a,b in ranges):
                raise ProposalError('PATCH_SCOPE_EXCEEDED: patch outside authorized region')
            if find == replacement:
                raise ProposalError('NO_IMPLEMENTATION_DELTA: unchanged patch')
            if any(start < old_end and old_start < end for old_start,old_end,_ in changes):
                raise ProposalError('PATCH_SCOPE_EXCEEDED: overlapping patches')
            changes.append((start,end,replacement))
        changed_chars = sum((end-start)+len(replacement) for start,end,replacement in changes)
        limit = spec.get('max_changed_chars')
        if type(limit) is not int or limit<=0 or changed_chars>limit:
            raise ProposalError('PATCH_SCOPE_EXCEEDED: change budget exceeded')
        result = original
        newline = '\r\n' if '\r\n' in original else '\n'
        for start,end,replacement in sorted(changes,reverse=True):
            result = result[:offsets[start]] + replacement.replace('\n',newline) + result[offsets[end]:]
        result = result.encode('utf8')
        after_hash = hashlib.sha256(result).hexdigest()
        if after_hash == before_hash:
            raise ProposalError('NO_IMPLEMENTATION_DELTA')
        outputs[name] = result
        receipts.append({'path':name,'before_sha256':before_hash,'after_sha256':after_hash,
            'policy_source_sha256':spec['source_sha256'],'changed_ranges':[
                {'start_char':start,'end_char':end,'start_line':text.count('\n',0,start)+1,
                 'end_line':text.count('\n',0,end)+1,'replacement_sha256':hashlib.sha256(replacement.encode()).hexdigest()}
                for start,end,replacement in changes], 'verdict':'BOUNDED_PATCH_WITH_SOURCE_DELTA'})
    return outputs, receipts


class LLMExecutor:
    descriptor = ExecutorDescriptor("llm.cheap@1", "bounded_llm", ("*",), ("filesystem.read", "filesystem.write"))

    def __init__(self, project_root: pathlib.Path | str, client: CompletionClient, config: ModelRoleConfig, *, max_rounds: int = 4, capability_ledger=None, semantic_protocol=False, protocol_trace=None, patch_policy=None):
        if config.role != "worker":
            raise ValueError("LLMExecutor requires worker model config")
        if semantic_protocol:
            if not callable(protocol_trace):raise ValueError("semantic protocol requires an audit sink")
            from cgkn.protocol.adapters import SemanticWorkerClient
            client=SemanticWorkerClient(client,protocol_trace)
        self.actions, self.client, self.config = BoundedFileActions(project_root), client, config
        self.resource_claims = {"workspace:" + str(pathlib.Path(project_root).resolve()): "write"}
        self.max_rounds = max_rounds
        self.local_test_timeout_seconds = 60
        self._cancelled=set()
        self.patch_policy = patch_policy
        self.model_configs = {}
        self.capability_ledger = capability_ledger

    def _apply_proposal(self, request: BlockExecutionRequest, proposal: dict[str, Any],
                        observations: list[dict[str, Any]], started: str, clock: float,
                        usage: Mapping[str, Any], metadata: Mapping[str, Any]) -> BlockExecutionResult:
        if proposal["needs_escalation"]:
            return self._result(request, BlockStatus.BLOCKED, started, clock,
                error=ExecutionError(ExecutionErrorCode.POLICY_BLOCKED,
                    str(proposal["escalation_reason"]), {"needs_escalation": True}),
                usage=usage, metadata={"proposal": proposal, **dict(metadata)})
        contract = request.task_context.node_config.get('leaf_contract')
        if not contract:
            raise ProposalError('INVALID_CONTRACT: worker requires ExecutionLeafContract')
        from cgkn.execution.file_actions import writable_path, candidate_files
        scope = set(candidate_files(self.actions.root,contract))
        scope.update(a['path'] for a in proposal['actions'] if a['action'] in {'write_file','patch_file'})
        protected = request.metadata.get('verified_partial_artifacts', {})
        current_protected = request.metadata.get('protected_existing_artifacts', {})
        for action in proposal['actions']:
            if action['action'] in {'write_file', 'patch_file'}:
                from cgkn.execution.node_effects import guard_effect
                guard_effect(request,'PERSISTENT_ARTIFACT_WRITE')
                normalized = self.actions._path(action['path']).relative_to(self.actions.root).as_posix()
                if not writable_path(contract,normalized):
                    raise PermissionError('write outside leaf target_scope: '+json.dumps({'requested_path':normalized,'allowed_paths':sorted(scope),'legal_action':'write only admitted targets or escalate to Agent for a new bounded capability'}))
                if normalized in protected and not request.task_context.node_config.get('verified_artifact_change_reason'):
                    raise PermissionError('verified partial artifact requires explicit Agent change reason')
                if normalized in current_protected and not request.task_context.node_config.get('verified_artifact_change_reason'):
                    raise PermissionError('current predecessor artifact requires explicit Agent change reason')
        if len(scope)>contract.get('max_candidate_files',128):
            raise PermissionError('candidate file bound exceeded before write')
        if any(_content_byte_len(a)>2_000_000 for a in proposal['actions']):
            raise PermissionError('candidate action exceeds byte bound')
        originals = {name: (self.actions._path(name).read_bytes() if self.actions._path(name).is_file() else None) for name in scope}
        results = list(observations)
        bounded_receipts = []
        bounded_outputs = None
        if self.patch_policy and any(a['action'] in {'write_file','patch_file'} for a in proposal['actions']):
            bounded_outputs, bounded_receipts = plan_bounded_patches(proposal['actions'], self.actions.root, self.patch_policy)
        try:
            if bounded_outputs is not None:
                for name, content in bounded_outputs.items():
                    self.actions._path(name).write_bytes(content)
                    results.append({'action': 'patch_file', 'path': name, 'bytes': len(content)})
            else:
                for action in proposal['actions']:
                    try:
                        observation = self.actions.apply(action)
                        if action['action'] == 'read_file':
                            observation['input_origin'] = 'worker_requested_read'
                        results.append(observation)
                    except PermissionError:
                        raise
                    except (OSError,RuntimeError) as exc:
                        if action['action'] not in {'read_file','list_files'}:raise
                        results.append({'action':action['action'],'path':action['path'],
                            'status':'FAILED','error_type':type(exc).__name__,'error':str(exc)})
        except Exception:
            for name, content in originals.items():
                path = self.actions._path(name)
                if content is None:
                    path.unlink(missing_ok=True)
                else:
                    path.write_bytes(content)
            raise
        modified = [item["path"] for item in results if item["action"] in {"write_file", "patch_file"}]
        return self._result(request, BlockStatus.SUCCEEDED, started, clock,
            outputs={"summary": proposal["summary"], "action_results": results,
                     "modified_files": modified, "expected_outputs": proposal["expected_outputs"]},
            usage=usage,
            metadata={"proposal": proposal, "bounded_patch_receipts": bounded_receipts,
                      **dict(metadata)})

    def _recovered_submission(self, request, recovery, started, clock):
        """Recover an existing candidate by hash without another Provider call."""
        import hashlib
        from cgkn.execution.file_actions import writable_path
        def failure(message, code=ExecutionErrorCode.INVALID_OUTPUT):
            return self._result(request, BlockStatus.FAILED, started, clock,
                error=ExecutionError(code, message,
                    {'submission_intent': 'recovered_candidate', 'outcome_unknown': False}))
        if not isinstance(recovery, Mapping) or type(recovery.get('submit')) is not bool:
            return failure('RECOVERED_SUBMISSION_REQUIRES_EXPLICIT_INTENT')
        hashes = recovery.get('candidate_hashes')
        if not isinstance(hashes, Mapping) or not hashes or len(hashes) > 64:
            return failure('RECOVERED_SUBMISSION_HASHES_REQUIRED')
        contract = request.task_context.node_config.get('leaf_contract') or {}
        rows = []; modified = []
        for name, expected in hashes.items():
            if not isinstance(name, str) or not isinstance(expected, str) or not writable_path(contract, name):
                return failure('RECOVERED_CANDIDATE_OUTSIDE_ADMITTED_SCOPE: ' + str(name),
                               ExecutionErrorCode.POLICY_BLOCKED)
            try: path = self.actions._path(name)
            except PermissionError as exc:
                return failure('RECOVERED_CANDIDATE_PATH_REJECTED: ' + str(exc),
                               ExecutionErrorCode.POLICY_BLOCKED)
            if not path.is_file():
                return failure('RECOVERED_CANDIDATE_MISSING: ' + name)
            actual = hashlib.sha256(path.read_bytes()).hexdigest()
            if actual != expected:
                return failure('RECOVERED_CANDIDATE_IDENTITY_MISMATCH: ' + name)
            rows.append({'action': 'recovered_candidate', 'path': name, 'sha256': actual})
            modified.append(name)
        return self._result(request, BlockStatus.SUCCEEDED, started, clock,
            outputs={'summary': str(recovery.get('summary') or 'Recovered candidate submitted'),
                     'action_results': rows, 'modified_files': modified, 'expected_outputs': list(hashes)},
            metadata={'submission_intent': 'recovered_candidate',
                      'recovery_source': str(recovery.get('source_attempt_ref') or ''),
                      'recovery_response_ref': str(recovery.get('source_response_ref') or ''),
                      'proposal': {'recovered_submission': recovery}})

    def cancel(self, project_id, run_id, node_id):
        self._cancelled.add((project_id,run_id,node_id))

    def execute(self, request: BlockExecutionRequest) -> BlockExecutionResult:
        started, clock = utc_now(), time.perf_counter()
        try:
            from cgkn.orchestration.capability_tree import CapabilityNode
            from cgkn.orchestration.leaf_contract import validate_leaf
            validate_leaf(CapabilityNode(request.node_id,capability_ref=request.component_ref,
                depends_on=request.dependency_result_refs,config=dict(request.task_context.node_config)))
            if not isinstance(self.actions,BoundedFileActions):
                raise ValueError('UNQUALIFIED_MATERIALIZATION_ADAPTER: bounded file contract required')
        except ValueError as exc:
            return self._result(request,BlockStatus.BLOCKED,started,clock,
                error=ExecutionError(ExecutionErrorCode.POLICY_BLOCKED,str(exc)))
        recovered=request.task_context.node_config.get('recovered_submission')
        if recovered is not None:
            checked=self._recovered_submission(request,recovered,started,clock)
            if checked.status != BlockStatus.SUCCEEDED or recovered['submit']:
                return checked
        selected = request.task_context.node_config.get('model_config_id', request.task_context.node_config.get('provider', self.config.model))
        if self.model_configs and selected not in self.model_configs:
            return self._result(request, BlockStatus.FAILED, started, clock, error=ExecutionError(ExecutionErrorCode.INVALID_OUTPUT, 'Unregistered worker provider'))
        route_decision=None
        if self.capability_ledger and self.model_configs:
            cfg=request.task_context.node_config
            route_decision=self.capability_ledger.route(str(cfg.get('task_class',request.component_ref)),self.model_configs,selected,
                operation=cfg.get('operation'),capability_scope={k:cfg.get(k,'UNKNOWN') for k in ('artifact_domain','environment','tool_identity')})
            selected=route_decision['selected_config']
        call_config = self.model_configs.get(selected, self.config)
        if request.task_context.node_config.get('response_output_tokens'):
            from dataclasses import replace
            call_config=replace(call_config,max_output_tokens=request.task_context.node_config['response_output_tokens'])
        context = request.task_context.as_dict()
        prompt = {"node_id": request.node_id, "goal": request.task_context.node_goal, "config": context["node_config"], "dependency_results": context["dependency_results"], "constraints": list(request.task_context.project_constraints), "acceptance": list(request.task_context.acceptance), "allowed_actions": sorted(ALLOWED_ACTIONS)}
        import json
        if getattr(self,'project_context',None):
            prompt['project_context']=self.project_context(request)
            missing=prompt['project_context'].get('documents',{}).get('missing_required',[])
            if missing:
                return self._result(request,BlockStatus.BLOCKED,started,clock,
                    error=ExecutionError(ExecutionErrorCode.POLICY_BLOCKED,'REQUIRED_CONTEXT_MISSING',
                        details={'missing_required':missing}))
        prompt['requestable_allocation']=getattr(self,'requestable_allocation',{})
        raw_prompt = json.dumps(prompt, ensure_ascii=False, sort_keys=True)
        usage: dict[str, Any] = {}
        completion_calls=[]
        observations: list[dict[str, Any]] = []
        try:
            observations = []
            contract=context['node_config'].get('leaf_contract',{})
            if 'local_process' not in contract.get('effect_domains',()):prompt['allowed_actions'].remove('run_tests')
            # Materialized, verified inputs are real Component inputs, not a
            # suggestion that the model guess upstream storage or interfaces.
            # The existing context envelope still enforces the total budget.
            reads={**contract.get('read_subjects',{}),**context['node_config'].get('resolved_read_subjects',{})}
            if set(context['node_config'].get('read_bindings',{}))-set(reads):
                raise PermissionError('FUTURE_INPUT_NOT_RESOLVED_BY_HOST')
            for name,expected in sorted(reads.items()):
                if name not in contract.get('read_scope',()) or name in contract.get('target_scope',()):
                    raise PermissionError('declared dependency input must be read-only and scoped')
                raw=self.actions._path(name).read_bytes()
                import hashlib
                actual=hashlib.sha256(raw).hexdigest()
                if actual!=expected:
                    raise PermissionError('OBJECT_VERSION_MISMATCH: declared dependency input changed')
                try:content=raw.decode('utf-8')
                except UnicodeDecodeError as exc:
                    raise PermissionError('declared source dependency is not UTF-8 text') from exc
                observations.append({'action':'read_file','path':name,'content':content,
                    'sha256':actual,'input_origin':'verified_milestone_dependency'})
            if recovered is not None:
                for name,expected in sorted(recovered['candidate_hashes'].items()):
                    raw=self.actions._path(name).read_bytes()
                    import hashlib
                    if hashlib.sha256(raw).hexdigest()!=expected:
                        raise PermissionError('RECOVERED_CANDIDATE_IDENTITY_MISMATCH: '+name)
                    observations.append({'action':'recovered_candidate','path':name,'bytes':len(raw),
                        'sha256':expected,'input_origin':'unaccepted_recovered_candidate',
                        'content_access':'Existing bounded read_file action; inspect relevant files before changing them'})
            if self.patch_policy:
                import hashlib
                prompt['bounded_patch_policy'] = self.patch_policy
                for name, spec in self.patch_policy.get('files', {}).items():
                    target = self.actions._path(name)
                    if not target.is_file() or hashlib.sha256(target.read_bytes()).hexdigest() != spec.get('source_sha256'):
                        raise ProposalError('OBJECT_VERSION_MISMATCH: patch policy source changed before dispatch')
                if not set(contract.get('target_scope', ())) <= set(self.patch_policy.get('files', {})):
                    raise ProposalError('PATCH_SCOPE_EXCEEDED: target not authorized before dispatch')
            repair=context['node_config'].get('repair_contract',{})
            # A repair Worker needs the current scoped targets as real inputs so it
            # can preserve compatible work and rewrite them in ONE round (without a
            # separate read round that would consume an extra Provider call). This
            # covers the action_version==2 full-file replacement path and the ordinary
            # repair path (an existing target plus a verified change reason).
            is_repair = (context['node_config'].get('verified_artifact_change_reason') is not None
                         or (context['node_config'].get('action_version')==2
                             and (repair.get('strategy_semantics',{}).get('full_file_write') is True or self.patch_policy)))
            if is_repair:
                # A complete replacement needs the current scoped target as a
                # real input. Existing bounds and path confinement still apply.
                for name in sorted(contract.get('target_scope',())):
                    target=self.actions._path(name)
                    if not target.exists():
                        continue  # New targets have no prior implementation.
                    raw=target.read_bytes()
                    try:content=raw.decode('utf-8')
                    except UnicodeDecodeError as exc:
                        raise PermissionError('repair target is not UTF-8 text') from exc
                    import hashlib
                    observations.append({'action':'read_file','path':name,'content':content,
                        'sha256':hashlib.sha256(raw).hexdigest(),'input_origin':'existing_repair_target'})
            import hashlib
            from cgkn.providers.gateway_client import GatewayCompletionError
            local_patch_receipts=[]
            repair_events=[]
            pending_completion=None
            pending_repair=None
            last_observation_fingerprint = None
            no_progress_rounds = 0
            for _ in range(self.max_rounds):
                if (request.project_id,request.run_id,request.node_id) in self._cancelled:
                    return self._result(request,BlockStatus.BLOCKED,started,clock,usage=usage,
                        outputs={'action_results':observations},
                        error=ExecutionError(ExecutionErrorCode.POLICY_BLOCKED,'delegation cancelled; candidate retained'))
                if time.perf_counter()-clock >= request.timeout_seconds:
                    raise TimeoutError('worker delegation deadline reached')
                if sum(max(1,c['attempts']) for c in completion_calls)>=self.max_rounds:
                    raise ValueError('worker call allocation exhausted; candidate retained for explicit continuation')
                from dataclasses import replace
                remaining=request.timeout_seconds-(time.perf_counter()-clock)
                if remaining<1:raise TimeoutError('worker delegation deadline reached')
                round_config=replace(call_config,timeout_seconds=min(call_config.timeout_seconds,remaining))
                raw_prompt = json.dumps({**prompt, "observations": observations}, ensure_ascii=False, sort_keys=True)
                from cgkn.providers.recording import recorded_execution
                if pending_completion is not None:
                    # A schema-invalid envelope that repaired to a valid worker
                    # proposal is already a paid response. Re-enter the normal
                    # loop with it instead of asking the model again.
                    completion=pending_completion;pending_completion=None
                    protocol_repair=pending_repair;pending_repair=None
                    if protocol_repair:repair_events.append(protocol_repair)
                else:
                    protocol_repair=None
                    try:
                        with recorded_execution(request):
                            from cgkn.execution.node_effects import guard_effect
                            guard_effect(request,'PROVIDER_CALL',resource_usage={'calls':1})
                            # A Worker reads through its own read_file action; the
                            # Agent-only context_operation/ref/reason fetch is not
                            # exposed here. SemanticWorkerClient already resolves the
                            # worker protocol internally, so both paths share one
                            # completion entry with a single operation schema.
                            complete=self.client.complete
                            completion = complete(system="你是有界 CGKN Worker，执行 Agent 分配的任务。只返回 JSON，且只输出 actions 数组（以及可选的 submit、needs_escalation/escalation_reason、local_proposal）。schema_version、node_id、summary、expected_outputs、confidence 是机械字段，由程序填充，不要生成。要更改当前尝试的分配，使用 local_proposal.request 并带 write_paths 和/或 max_output_tokens，且须在可请求边界内。Host 持有整个动作批次直到再次准入；授权后按 config 中的实际分配继续。只提议 read/list/write/patch/run_tests 动作。把实现与本地测试组织在已准入的 component roots 或精确 target 文件内。读取动作会返回供你下一次响应的观察。写入延续该委派。当授予 local_process 时，用 run_tests 带相对候选测试路径获取真实本地结果、检查失败并在已准入范围内修复。准备好后，用空 actions 数组提交候选，或在最终动作批次中带 submit:true；本地测试绝不建立独立验收。不要重新定义项目目标或 DAG。大文件每轮只写一个（每个响应一个 write_file，或一个 patch_file 批次）；不要试图在单个响应中输出所有 target 文件，否则会触及每轮 token 上限而截断。多行文本（如 Markdown）用 write_file 的 content 传字符串数组（每行一个字符串，Host 用换行连接），避免在单个 JSON 字符串里内嵌换行等控制字符。重写文件前先用 read_file 读取，优先用 patch_file 做保留兼容工作的定向编辑。你跨所有轮的累计输出受剩余预算约束，因此最小化总输出：用小定向编辑（几百 token）的 patch_file 而非整文件的 write_file（数千 token），仅当无法用补丁修复时才重写整个文件。", user=raw_prompt, schema_name="cgkn_worker_proposal", schema=scoped_worker_schema(contract,request.node_id), config=round_config)
                    except GatewayCompletionError as exc:
                        completed=getattr(exc,'completed_response',{}) or {}
                        raw_text=completed.get('output_text') or (completed.get('cgkn_raw_defer') or {}).get('raw_text')
                        if exc.category!='schema_validation_failed' or exc.outcome_unknown or not raw_text:
                            raise
                        measured=dict(completed.get('usage',{}) or {})
                        raw_finish=str((completed.get('cgkn_raw_defer') or {}).get('finish_reason') or 'stop')
                        raw_candidate={'id':str(completed.get('id') or ''),
                            'model':str(completed.get('model') or ''),
                            'usage':dict(completed.get('usage') or {}),
                            'routing':dict(completed.get('cgkn_model_identity') or {}),
                            'finish_reason':raw_finish,'raw_text':raw_text}
                        parsed=None;filled=[]
                        try:
                            parsed=parse_json_object(raw_text)
                            if not isinstance(parsed,dict) or not isinstance(parsed.get('actions'),list):
                                raise ProposalError('schema repair is limited to a worker proposal envelope with an explicit actions array')
                            repaired,filled=repair_worker_envelope(parsed,request.node_id)
                            proposal=validate_worker_proposal(repaired,request.node_id)
                        except (ValueError,ProposalError) as repair_error:
                            from cgkn.providers.finish_reason import finish_disposition
                            return self._result(request,BlockStatus.FAILED,started,clock,
                                error=ExecutionError(ExecutionErrorCode.INVALID_OUTPUT,str(repair_error),
                                    {'failure_domain':'MODEL_OUTPUT','failure_class':'schema','category':'schema_repair_failed','outcome_unknown':False,
                                     'repair_filled_fields':filled,
                                     'missing_fields':[k for k in WORKER_ENVELOPE_FIELDS if not isinstance(parsed,dict) or k not in parsed]}),
                                usage={**usage,**measured},
                                metadata={**finish_disposition('schema_incomplete'),
                                    'provider_error_category':exc.category,
                                    'protocol_repair':{'filled_fields':filled,'business_actions_preserved':True,
                                        'validation_error':str(repair_error)},
                                    'raw_provider_response':completed})
                        from cgkn.providers.finish_reason import classify_finish,finish_disposition
                        if classify_finish(raw_finish) in {'OUTPUT_TOKEN_LIMIT','STREAM_TRUNCATED','TRANSPORT_INTERRUPTED','TIMEOUT','UNKNOWN'}:
                            return self._result(request,BlockStatus.FAILED,started,clock,
                                error=ExecutionError(ExecutionErrorCode.INVALID_OUTPUT,
                                    'schema repair incomplete: '+classify_finish(raw_finish),
                                    {'failure_domain':'MODEL_OUTPUT','category':'schema_repair_incomplete',
                                     'outcome_unknown':False,'repair_filled_fields':filled}),
                                usage={**usage,**measured},
                                metadata={**finish_disposition(raw_finish),
                                    'provider_error_category':exc.category,
                                    'protocol_repair':{'filled_fields':filled,'business_actions_preserved':True,
                                        'validation_error':'response finish reason does not prove a complete candidate'},
                                    'raw_provider_response':raw_candidate})
                        from types import SimpleNamespace
                        pending_completion=SimpleNamespace(model=str(completed.get('model') or call_config.model_id or call_config.model),
                            request_id=str(completed.get('id') or ''),usage=measured,
                            routing=dict(completed.get('cgkn_model_identity') or {}),attempts=1,
                            raw_finish_reason=raw_finish,text=json.dumps(proposal,ensure_ascii=False))
                        pending_repair={'filled_fields':filled,'provider_error_category':exc.category,
                            'business_actions_preserved':True,'raw_provider_response':raw_candidate}
                        continue
                completion_calls.append({'model':completion.model,'request_id':completion.request_id,'usage':dict(completion.usage),'routing':dict(completion.routing),'attempts':completion.attempts,'raw_finish_reason':completion.raw_finish_reason})
                usage=dict(completion.usage) | {'model':completion.model,'routing':dict(completion.routing),'request_id':completion.request_id,'completion_calls':completion_calls,'provider_attempts':sum(x['attempts'] for x in completion_calls)}
                for key,alias in [('input_tokens','prompt_tokens'),('output_tokens','completion_tokens'),('total_tokens','total_tokens')]:
                    samples=[x['usage'].get(key,x['usage'].get(alias)) for x in completion_calls]
                    if any(v is not None for v in samples):usage[key]=sum(samples) if all(isinstance(v,(int,float)) for v in samples) else None
                semantic_calls=[call for row in completion_calls for call in row['usage'].get('semantic_calls',[])]
                if semantic_calls:
                    usage.update(semantic_calls=semantic_calls,
                        semantic_decision_attempts=sum(c.get('call_kind')=='semantic_decision_attempt' for c in semantic_calls),
                        schema_repair_attempts=sum(c.get('call_kind')=='schema_repair_attempt' for c in semantic_calls),
                        admission_correction_attempts=sum(c.get('call_kind')=='admission_correction_attempt' for c in semantic_calls))
                if time.perf_counter()-clock>=request.timeout_seconds:
                    raise TimeoutError('worker delegation deadline reached before applying response')
                proposal = validate_worker_proposal(parse_json_object(completion.text), request.node_id)
                requested=proposal.get('local_proposal',{}).get('request')
                if requested:
                    # Settled model response, not an unknown external effect. No action
                    # from this batch has run. Session owns recompilation and Admission.
                    current=request.task_context.node_config
                    paths=requested.get('write_paths',[]) if isinstance(requested,dict) else []
                    output=requested.get('max_output_tokens') if isinstance(requested,dict) else None
                    if (not isinstance(requested,dict) or set(requested)-{'write_paths','max_output_tokens'}
                            or not isinstance(paths,list) or any(not isinstance(x,str) for x in paths)
                            or (output is not None and (type(output) is not int or output<0))):
                        raise ProposalError('INVALID_ALLOCATION_REQUEST')
                    from cgkn.execution.file_actions import writable_path
                    changed=any(not writable_path(contract,n) for n in paths) or bool(output and output!=call_config.max_output_tokens)
                    if changed:
                        return self._result(request,BlockStatus.BLOCKED,started,clock,
                            error=ExecutionError(ExecutionErrorCode.POLICY_BLOCKED,'WORKER_ALLOCATION_REQUIRED',{'outcome_unknown':False}),
                            usage=usage,metadata={'worker_allocation_request':requested,'pending_proposal':proposal,
                                'effects_applied':False,'requested_from_permit':request.metadata.get('node_execution_permit',{}).get('permit_id')})
                if proposal["needs_escalation"]:
                    from cgkn.providers.finish_reason import finish_disposition
                    return self._apply_proposal(request, proposal, observations, started, clock, usage,
                                                {**finish_disposition(completion.raw_finish_reason),'bounded_patch_receipts':local_patch_receipts,
                                                 **({'protocol_repairs':repair_events} if repair_events else {})})
                if not proposal["actions"]:
                    # A completed no-op is an executor observation, never proof
                    # of a delivered change. The Host's independent progress and
                    # deliverable checks reject writing tasks with no delta and
                    # retain that evidence for the next planning decision.
                    from cgkn.providers.finish_reason import finish_disposition
                    usage.update(context_chars=len(raw_prompt), dependency_count=len(context['dependency_results']))
                    from dataclasses import asdict
                    from cgkn.state.task_feedback import digest
                    usage.update(config_hash=digest(asdict(call_config)), context_hash=digest(raw_prompt),
                                 route_decision=route_decision)
                    return self._apply_proposal(request, proposal, observations, started, clock, usage,
                                                {**finish_disposition(completion.raw_finish_reason),'bounded_patch_receipts':local_patch_receipts,
                                                 **({'protocol_repairs':repair_events} if repair_events else {})})
                before = len(observations)
                file_actions = [a for a in proposal['actions'] if a['action'] != 'run_tests']
                if file_actions:
                    applied = self._apply_proposal(request, {**proposal, 'actions':file_actions},
                        observations, started, clock, usage, {})
                    if not applied.succeeded: return applied
                    observations = applied.as_dict()['outputs']['action_results']
                    local_patch_receipts.extend(applied.metadata.get('bounded_patch_receipts',()))
                for action in proposal['actions']:
                    if action['action'] != 'run_tests': continue
                    from cgkn.execution.file_actions import writable_path
                    target=self.actions._path(action['path'])
                    name=target.relative_to(self.actions.root).as_posix()
                    allowed=(writable_path(contract,name) or name in contract.get('component_roots',()))
                    if not allowed or not target.exists() or name.startswith('-'):
                        raise PermissionError('local test subject must exist within admitted candidate scope')
                    if 'local_process' not in contract['effect_domains']:
                        raise PermissionError('local test subprocess not admitted')
                    from dataclasses import replace
                    from cgkn.executors.local import PythonTestExecutor
                    test_config={'pytest_args':['-q','-p','no:cacheprovider',str(target)], 'cwd':'.'}
                    test_context=replace(request.task_context,node_config=test_config)
                    test_request=replace(request,task_context=test_context,
                        timeout_seconds=min(self.local_test_timeout_seconds,max(.001,request.timeout_seconds-(time.perf_counter()-clock))))
                    tested=PythonTestExecutor(self.actions.root).execute(test_request)
                    for source,expected in contract.get('read_subjects',{}).items():
                        if hashlib.sha256(self.actions._path(source).read_bytes()).hexdigest()!=expected:
                            raise PermissionError('local test mutated a read-only input')
                    observations.append({'action':'run_tests' ,'path':name,'status':tested.status.value,
                        'outputs':tested.as_dict()['outputs'],'error':tested.error.as_dict() if tested.error else None,
                        'acceptance':'LOCAL_OBSERVATION_ONLY'})
                    if tested.status is BlockStatus.TIMED_OUT or (tested.error and tested.error.details.get('outcome_unknown')):
                        return self._result(request,BlockStatus.BLOCKED,started,clock,usage=usage,
                            outputs={'action_results':observations},
                            error=ExecutionError(ExecutionErrorCode.EXECUTION_ERROR,'local subprocess outcome requires reconciliation',{'outcome_unknown':True}),retryable=False)
                if proposal.get('submit'):
                    # The last action batch and an explicit submission intent may
                    # arrive together. The Host still runs the independent
                    # deliverable check; submission never bypasses it.
                    from cgkn.providers.finish_reason import finish_disposition
                    modified=[row.get('path') for row in observations
                              if isinstance(row,dict) and row.get('action') in {'write_file','patch_file'}]
                    terminal=self._apply_proposal(request,{**proposal,'actions':[]},observations,started,clock,usage,
                        {**finish_disposition(completion.raw_finish_reason),'bounded_patch_receipts':local_patch_receipts,
                         'submission_intent':'explicit','submitted_files':modified,
                         **({'protocol_repairs':repair_events} if repair_events else {})})
                    return replace(terminal,outputs={**terminal.outputs,'modified_files':modified})
                from cgkn.execution.file_actions import candidate_files
                state_hashes={n:hashlib.sha256(self.actions._path(n).read_bytes()).hexdigest()
                    for n in candidate_files(self.actions.root,contract) if self.actions._path(n).is_file()}
                fingerprint = hashlib.sha256(json.dumps({'observations':observations[before:],'files':state_hashes}, ensure_ascii=False, sort_keys=True).encode("utf-8")).hexdigest()
                if fingerprint == last_observation_fingerprint:
                    no_progress_rounds += 1
                else:
                    no_progress_rounds = 0
                    last_observation_fingerprint = fingerprint
                if no_progress_rounds >= 2:
                    return self._result(request, BlockStatus.BLOCKED, started, clock,
                        outputs={"action_results": observations},
                        error=ExecutionError(ExecutionErrorCode.POLICY_BLOCKED,
                                              "NO_LOCAL_PROGRESS: repeated local observations without artifact delta"),
                        usage=usage)
            else:
                return self._result(request, BlockStatus.BLOCKED, started, clock, outputs={"action_results": observations}, error=ExecutionError(ExecutionErrorCode.POLICY_BLOCKED, "worker observation resource bound reached"),usage=usage)
        except TimeoutError as exc:
            return self._result(request, BlockStatus.TIMED_OUT, started, clock, error=ExecutionError(ExecutionErrorCode.TIMEOUT, str(exc)), usage=usage, retryable=True)
        except (OSError, ValueError, PermissionError, RuntimeError) as exc:
            if isinstance(exc, RuntimeError) and str(exc).startswith("PROVIDER_BUDGET_EXHAUSTED"):
                return self._result(request, BlockStatus.BLOCKED, started, clock, usage=usage,
                    error=ExecutionError(ExecutionErrorCode.EXECUTION_ERROR, str(exc),
                        {"failure_domain": "BUDGET", "budget_blocked": True,
                         "category": "budget", "outcome_unknown": False}),
                    retryable=False, metadata={"finish_reason": "budget_blocked"})
            from cgkn.protocol.normalization import ContractError
            if isinstance(exc,ContractError):
                calls=[call for row in completion_calls for call in row['usage'].get('semantic_calls',[])]+getattr(exc,'semantic_calls',[])
                measured={'semantic_calls':calls,'semantic_decision_attempts':sum(c.get('call_kind')=='semantic_decision_attempt' for c in calls),
                    'schema_repair_attempts':sum(c.get('call_kind')=='schema_repair_attempt' for c in calls),
                    'admission_correction_attempts':sum(c.get('call_kind')=='admission_correction_attempt' for c in calls),
                    'provider_attempts':sum(c.get('provider_attempts',0) for c in calls)}
                for key,alias in [('input_tokens','prompt_tokens'),('output_tokens','completion_tokens')]:
                    values=[x['usage'].get(key,x['usage'].get(alias)) for x in calls]
                    measured[key]=sum(values) if values and all(type(v) in (int,float) for v in values) else None
                return self._result(request,BlockStatus.FAILED,started,clock,usage={**usage,**measured},
                    error=ExecutionError(ExecutionErrorCode.INVALID_OUTPUT,exc.code,{'failure_domain':exc.details.get('failure_domain','HARNESS' if exc.code=='WORKER_REQUIRED_CONTRACT_MISSING' else 'MODEL_OUTPUT'),'protocol_error':exc.as_dict(),'outcome_unknown':False}),
                    metadata={'semantic_protocol':'v1','acceptance':'NOT_INFERRED'},retryable=False)
            from cgkn.providers.gateway_client import GatewayCompletionError
            from cgkn.providers.streaming_sse import StreamError
            from cgkn.providers.finish_reason import finish_disposition, failure_origin
            if isinstance(exc,StreamError):
                return self._result(request,BlockStatus.BLOCKED,started,clock,usage=usage,
                    metadata={**finish_disposition(exc.code,outcome_unknown=exc.outcome_unknown),
                        'raw_partial_response':exc.response},
                    error=ExecutionError(ExecutionErrorCode.EXECUTION_ERROR,exc.code,
                        {'outcome_unknown':exc.outcome_unknown,**failure_origin(exc.code)}),retryable=False)
            if isinstance(exc,GatewayCompletionError) and exc.category=='schema_validation_failed' and not exc.outcome_unknown:
                completed=getattr(exc,'completed_response',{}) or {}
                measured=dict(completed.get('usage',{}))
                if completed.get('model'):measured['model']=completed['model']
                if completed.get('cgkn_model_identity'):measured['routing']=completed['cgkn_model_identity']
                raw_text = completed.get('output_text') or (completed.get('cgkn_raw_defer') or {}).get('raw_text')
                if raw_text:
                    try:
                        repaired, filled = repair_worker_envelope(parse_json_object(raw_text), request.node_id)
                        proposal = validate_worker_proposal(repaired, request.node_id)
                        if proposal['actions']:
                            raise ProposalError('schema repair cannot terminate a development delegation; preserve candidate and return protocol evidence')
                        return self._apply_proposal(
                            request, proposal, list(observations), started, clock,
                            {**usage, **measured},
                            {**finish_disposition('schema_repair'),
                             'provider_error_category': exc.category,
                             'protocol_repair': {'filled_fields': filled,
                                                 'business_actions_preserved': True},
                             'raw_provider_response': completed})
                    except (ValueError, ProposalError, PermissionError):
                        pass
                return self._result(request,BlockStatus.FAILED,started,clock,
                    error=ExecutionError(ExecutionErrorCode.INVALID_OUTPUT,str(exc),
                        {'failure_class':'schema','failure_domain':'MODEL_OUTPUT','category':exc.category,'outcome_unknown':False,
                         'missing_fields': _missing_envelope_fields(completed)}),
                    usage={**usage,**measured},retryable=False,
                    metadata={**finish_disposition('schema_incomplete'),'provider_error_category':exc.category,
                        'raw_provider_response':completed})
            if isinstance(exc,GatewayCompletionError) and exc.category=='provider_request_rejected_before_send' and getattr(exc,'provider_dispatched',None) is False:
                return self._result(request,BlockStatus.BLOCKED,started,clock,
                    error=ExecutionError(ExecutionErrorCode.POLICY_BLOCKED,str(exc),
                        {'failure_class':'input_bound','failure_domain':'HARNESS','category':exc.category,'outcome_unknown':False,'provider_dispatched':False}),
                    usage=usage,retryable=False,metadata={**finish_disposition('local_input_bound'),'provider_error_category':exc.category})
            if isinstance(exc,GatewayCompletionError):
                return self._result(request,BlockStatus.BLOCKED,started,clock,
                    error=ExecutionError(ExecutionErrorCode.EXECUTION_ERROR,exc.category,
                        {**failure_origin(exc.category),'category':exc.category,'outcome_unknown':exc.outcome_unknown}),
                    usage=usage,retryable=False,metadata={**finish_disposition(
                        exc.category if exc.category.startswith('stream_') else 'provider_error',
                        outcome_unknown=exc.outcome_unknown),'provider_error_category':exc.category})
            code = ExecutionErrorCode.POLICY_BLOCKED if isinstance(exc, PermissionError) else ExecutionErrorCode.INVALID_OUTPUT if isinstance(exc, (ValueError, ProposalError)) else ExecutionErrorCode.EXECUTION_ERROR
            return self._result(request, BlockStatus.FAILED, started, clock, error=ExecutionError(code, str(exc)), usage=usage, retryable=isinstance(exc, RuntimeError))

    @staticmethod
    def _result(request: BlockExecutionRequest, status: BlockStatus, started: str, clock: float, *, outputs: Mapping[str, Any] | None = None, error: ExecutionError | None = None, usage: Mapping[str, Any] | None = None, metadata: Mapping[str, Any] | None = None, retryable: bool = False) -> BlockExecutionResult:
        return BlockExecutionResult(project_id=request.project_id, run_id=request.run_id, attempt_id=request.attempt_id, node_id=request.node_id, executor_ref=request.executor_ref, status=status, outputs=outputs or {}, error=error, started_at=started, ended_at=utc_now(), duration_ms=max(0, int((time.perf_counter() - clock) * 1000)), usage=usage or {}, metadata=metadata or {}, retryable=retryable)
