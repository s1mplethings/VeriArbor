from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass, field
from typing import Any, Mapping

from cgkn.orchestration.capability_tree import CapabilityTree, _thaw
from cgkn.orchestration.tree_edits import TreeEdit, EDIT_PAYLOAD_KEYS
from cgkn.providers import CompletionClient, ModelRoleConfig, ProviderCompletion, parse_json_object

from .composer_contract import parse_tree_edit


AGENT_SCHEMA: dict[str, Any] = {
    "type": "object", "additionalProperties": False,
    "required": ["schema_version", "decision_id", "summary", "reason", "edits", "request_run", "finish", "needs_escalation", "escalation_reason"],
    "properties": {
        "schema_version": {"const": "1.0"}, "decision_id": {"type": "string"}, "summary": {"type": "string"}, "reason": {"type": "string"},
        "edits": {"type": "array", "items": {"type": "object", "additionalProperties": False, "required": ["edit_id", "operation", "node_id", "payload", "provenance"], "properties": {
            "edit_id": {"type": "string"}, "operation": {"enum": ["add_node", "remove_node", "replace_node", "move_node", "add_dependency", "remove_dependency", "replace_executor", "update_config", "retry_node"]}, "node_id": {"type": "string"},
            "payload": {"type": "object"}, "provenance": {"type": "object"}
        }}}, "request_run": {"type": "boolean"}, "finish": {"type": "boolean"},
        "needs_escalation": {"type": "boolean"}, "escalation_reason": {"type": "string"},
    },
}


# Advertise the same operation-specific payload boundary enforced by TreeEdit.
AGENT_SCHEMA['properties']['edits']['items']['allOf']=[
    {'if':{'required':['operation'],'properties':{'operation':{'const':operation}}},
     'then':{'properties':{'payload':{'type':'object','properties':{
                                    **{key:{} for key in sorted(keys)},
                                    **({'node_id':{'type':'string','minLength':1,
                                        'description':'Compatibility alias for edit.node_id; if both are present they must match. Host canonicalizes before compilation.'}} if operation=='add_node' else {})},
                                    'additionalProperties':False}}}}
    for operation,keys in sorted(EDIT_PAYLOAD_KEYS.items()) if operation in AGENT_SCHEMA['properties']['edits']['items']['properties']['operation']['enum']
]


from cgkn.orchestration.admission import AgentDecisionContext, AgentDecision, AgentDecisionValidationError


def action_interface(schema):
    """Describe the actual response schema, including adapter restrictions."""
    if 'properties' not in schema:
        schema=next((s for s in schema.get('anyOf',[]) if 'edits' in s.get('properties',{})),{})
    props=schema.get('properties',{})
    controls=[key for key in ('request_run','finish','needs_escalation') if key in props]
    if 'STOP' in props.get('campaign_action',{}).get('properties',{}).get('operation',{}).get('enum',[]):
        controls.append('campaign_action:STOP')
    return {'allowed_operations':props.get('edits',{}).get('items',{}).get('properties',{}).get('operation',{}).get('enum',[]),
            'allowed_controls':controls,'control_conditions':'finish requires current independent Root verification; needs_escalation pauses without success; campaign STOP requires an active campaign'}


def decision_failure_feedback(value, schema, stage, *, errors=(), reason='', edit_index=None):
    """Diagnostic projection into existing feedback; never an authorization."""
    interface=action_interface(schema);violations=[]
    edits=value.get('edits',[]) if isinstance(value,dict) else []
    edits=edits if isinstance(edits,list) else []
    def leaves(error):
        if error.context:
            for child in error.context:yield from leaves(child)
        else:yield error
    for error in errors:
        for item in leaves(error):
            path=list(item.absolute_path)
            if len(path)<2 or path[0]!='edits' or not isinstance(path[1],int):continue
            if path[1]>=len(edits) or not isinstance(edits[path[1]],dict):continue
            edit=edits[path[1]];payload=edit.get('payload',{})
            config=payload.get('config',{}) if isinstance(payload,dict) else {}
            config=config if isinstance(config,dict) else {}
            allowed=list(item.schema.get('properties',{})) if isinstance(item.schema,dict) else []
            invalid=sorted(set(item.instance)-set(allowed)) if item.validator=='additionalProperties' and isinstance(item.instance,dict) else []
            violations.append({'operation':edit.get('operation'),'node_id':edit.get('node_id'),
                'executor_ref':config.get('executor_ref'),'field_path':path,'invalid_fields':invalid,
                'reason':item.message,'actual':len(item.instance) if item.validator in {'minItems','maxItems'} else item.instance,
                'rule':{item.validator:item.validator_value},'allowed_fields':allowed,'allowed_operations':interface['allowed_operations']})
    if not violations:
        indices=[edit_index] if edit_index is not None and edit_index<len(edits) else range(len(edits))
        for index in indices:
            edit=edits[index]
            if not isinstance(edit,dict):continue
            violations.append({'operation':edit.get('operation'),'node_id':edit.get('node_id'),
                'field_path':['edits',index],'reason':reason,'allowed_operations':interface['allowed_operations']})
    return {**interface,'failure_stage':stage,'violations':violations,'direct_retry_allowed':False,
            'next_action_hint':'Inspect the listed field and current interface. Retain Executor, input identity, effects and checker for in-place repair; otherwise propose an authorized new capability and explicit dependency edits. Use needs_escalation if no permitted action is available. Re-submit only a corrected proposal or after material preconditions change.'}


def rejection_identity(value, context, policy=None):
    """Bound rejection reuse to actions and formal facts, not prose/decision IDs."""
    def digest(value):return hashlib.sha256(json.dumps(value,sort_keys=True,ensure_ascii=False,default=str).encode()).hexdigest()
    value=value if isinstance(value,dict) else {'invalid_payload':value}
    action={k:value[k] for k in ('request_run','finish','needs_escalation','goal_plan','campaign_action','invalid_payload') if k in value}
    edits=value.get('edits',[])
    action['edits']=[{k:v for k,v in e.items() if k not in {'edit_id','provenance'}} if isinstance(e,dict) else e for e in edits] if isinstance(edits,list) else edits
    # This hash includes the previous rejection feedback. It is compiler
    # provenance, not a changed operation or prerequisite; retaining it made
    # identical rejected semantic actions generate an unbounded new identity.
    for edit in action['edits'] if isinstance(action['edits'],list) else []:
        if isinstance(edit,dict) and isinstance(edit.get('payload'),dict):
            payload=dict(edit['payload']);config=payload.get('config')
            if isinstance(config,dict):
                payload['config']={k:v for k,v in config.items() if k!='semantic_table_hash'}
                edit['payload']=payload
    audit=value.get('decision_audit',{})
    audit=audit if isinstance(audit,dict) else {}
    action['bindings']={k:audit[k] for k in ('capability_claim','requirement_refs') if k in audit}
    facts={'tree':context.tree.as_dict(),'catalog':_thaw(context.capability_catalog),'known':sorted(context.known_capabilities),
           'acceptance':_thaw(context.goal_acceptance),'results':_thaw(context.execution_results),'policy':policy,
           'goal':context.goal,'project':context.project_id,'run':context.run_id,
           'intent':_thaw(context.project_intent)}
    return {'proposal_fingerprint':digest(action),'preconditions_fingerprint':digest(facts)}


def normalize_root_parent(edit: dict[str, Any]) -> dict[str, Any]:
    """Canonicalize root and explicit identity aliases, never infer graph choices."""
    item = dict(edit)
    payload = dict(item.get("payload", {}))
    if item.get("operation") == "add_node":
        if "node_id" in payload:
            alias = payload.pop("node_id")
            if not isinstance(alias, str) or not alias:
                raise ValueError("add_node payload.node_id alias must be a nonempty string")
            if "node_id" in item and item["node_id"] != alias:
                raise ValueError("add_node node_id conflicts with payload.node_id")
            item["node_id"] = alias
        if payload.get("parent_id") is None:
            payload["parent_id"] = ""
    item["payload"] = payload
    return item

def parse_agent_decision(value: Mapping[str, Any], completion: ProviderCompletion, raw_context: str) -> AgentDecision:
    required = set(AGENT_SCHEMA["required"])
    if set(value) - {"goal_plan", "decision_audit", "campaign_action"} != required or value.get("schema_version") != "1.0":
        raise ValueError("agent decision has invalid envelope")
    edits_raw = value.get("edits")
    if not isinstance(edits_raw, list):
        raise ValueError("agent edits must be a list")
    normalized_edits: list[dict[str, Any]] = []
    for raw in edits_raw:
        if not isinstance(raw, dict):
            continue
        normalized_edits.append(normalize_root_parent(raw))
    edits = tuple(parse_tree_edit(item) for item in normalized_edits)
    if len(edits) != len(edits_raw):
        raise ValueError("agent edit must be an object")
    if any(item.operation not in {"add_node", "remove_node", "replace_node", "move_node", "add_dependency", "remove_dependency", "replace_executor", "update_config", "retry_node"} for item in edits):
        raise ValueError("agent proposed an unauthorized operation")
    for item in edits:
        if item.operation == "add_node":
            if set(item.payload) != {"capability_ref", "parent_id", "depends_on", "config"}:
                raise ValueError("agent add_node payload is not canonical")
        elif item.operation == "update_config" and set(item.payload) != {"config"}:
            raise ValueError("agent update_config payload is not canonical")
        elif item.operation == "retry_node" and item.payload:
            raise ValueError("agent retry_node payload must be empty")
    controls = sum(bool(value[name]) for name in ("request_run", "finish", "needs_escalation"))
    if controls != 1 and not (controls == 0 and (value.get("goal_plan") or value.get('campaign_action')
            or value.get('decision_audit',{}).get('project_evidence'))):
        raise ValueError("agent decision must choose exactly one control outcome")
    audit=value.get('decision_audit',{})
    if audit:
        allowed={'capability_claim','requirement_refs','facts','expected_improvement','alternatives_considered','expected_outcome','context_adaptation','project_evidence'}
        if (not isinstance(audit,dict) or set(audit)-allowed or
            not isinstance(audit.get('expected_outcome'),str) or not audit['expected_outcome'].strip()):
            raise ValueError('public decision audit requires a concrete expected_outcome')
        if 'alternatives_considered' in audit and (not isinstance(audit['alternatives_considered'],list) or
                any(not isinstance(x,str) for x in audit['alternatives_considered'])):
            raise ValueError('alternatives_considered must be a list when supplied')
    if 'capability_claim' in audit:
        claim = audit['capability_claim']
        allowed = {'target_capability_id', 'target_gap_id', 'strategy_capabilities',
                   'exploration_reason', 'exploration_budget', 'exploration_measure'}
        if not isinstance(claim, dict) or set(claim) - allowed:
            raise ValueError('invalid capability claim')
    return AgentDecision(str(value["decision_id"]), str(value["summary"]), str(value["reason"]), edits, bool(value["request_run"]), bool(value["finish"]), bool(value["needs_escalation"]), str(value["escalation_reason"]), {"model": completion.model, "routing": dict(completion.routing), "request_id": completion.request_id, "usage": dict(completion.usage), "attempts": completion.attempts}, hashlib.sha256(raw_context.encode()).hexdigest(), len(raw_context), value.get("goal_plan"),audit,value.get('campaign_action'))


class AgentComposer:
    additional_instructions = ''
    decision_schema_name = 'cgkn_agent_decision'
    decision_schema = None
    from cgkn.protocol.exchange import MAX_CONTEXT_EXPANSIONS
    max_context_expansions = MAX_CONTEXT_EXPANSIONS

    def __init__(self, client: CompletionClient, config: ModelRoleConfig, *, require_decision_audit=False, allow_goal_plan=True, semantic_tables=None, protocol_trace=None, context_resolver=None, context_policy=None, planner_mode='EXECUTION_MODE'):
        if config.role != "agent":
            raise ValueError("AgentComposer requires agent model config")
        self.client, self.config = client, config
        self.last_provider_payload = {}
        if planner_mode not in {'EXECUTION_MODE','MILESTONE_MODE'}:
            raise ValueError('unsupported planner mode')
        self.planner_mode = planner_mode
        self.semantic_tables=semantic_tables or (self._milestone_snapshot if planner_mode=='MILESTONE_MODE' else None)
        self.protocol_trace=protocol_trace
        self.context_resolver,self.context_policy=context_resolver,context_policy
        self._explicit_context_resolver=context_resolver
        if self.semantic_tables is not None and not callable(protocol_trace):raise ValueError("semantic protocol requires an audit sink")
        self.require_decision_audit,self.allow_goal_plan=require_decision_audit,allow_goal_plan

    def declare_milestone(self, context, *, namespace, requirement_refs, checker_ref, subject_ref=None, artifact_subject=False):
        """Declare one current milestone through this same Planner/client.

        Returns a proposal, never committed state or an acceptance verdict.
        The ProjectSession application adapter owns admission into its existing
        GoalAcceptance plan and registry; no second lifecycle is introduced.
        """
        if self.planner_mode != 'MILESTONE_MODE' or not callable(self.protocol_trace):
            raise ValueError('MILESTONE_MODE and durable protocol trace required')
        if self._explicit_context_resolver is None:
            from cgkn.protocol.adaptive_context import public_context_view
            _,self.context_resolver=public_context_view(context.as_dict(),inline_small=True)
        from cgkn.protocol.declaration import MilestoneContractCompiler
        from cgkn.protocol.compiler import TableSnapshot
        from cgkn.protocol.exchange import exchange
        from cgkn.protocol.normalization import ContractError
        acceptance = _thaw(context.goal_acceptance)
        if not set(requirement_refs) <= acceptance.get('requirements',{}).keys():
            raise ValueError('milestone requirement bindings are not registered')
        if checker_ref not in acceptance.get('checker_bindings',{}).values():
            raise ValueError('milestone independent checker is not registered')
        if subject_ref is not None and subject_ref not in acceptance.get('subject_identities',{}):
            raise ValueError('milestone subject is not registered')
        public = {'goal':context.goal, 'project_intent':_thaw(context.project_intent),
            'verified_state':[{'acceptance':g['acceptance'],'verdict':g['verdict']}
                              for g in acceptance.get('goals',()) if g.get('verdict') == 'VERIFIED'],
            'unresolved_acceptance':[{'acceptance':g['acceptance'],'verdict':g.get('verdict')}
                                     for g in acceptance.get('goals',()) if g.get('verdict') != 'VERIFIED'],
            'current_requirements':{r:acceptance.get('requirements',{}).get(r) for r in requirement_refs},
            'dependency_contracts':self._milestone_dependencies(acceptance,requirement_refs),
            'failure_details':_thaw(context.failure_details),
            'task_feedback':_thaw(context.task_feedback),
            'relevant_knowledge':_thaw(context.retrieved_knowledge)}
        source = f'{context.project_id}:{context.run_id}:milestone-decision:{context.decision_number}'
        compiler = MilestoneContractCompiler()
        layouts=[acceptance['requirements'][r]['artifact_layout'] for r in requirement_refs
                 if 'artifact_layout' in acceptance['requirements'][r]]
        if layouts and any(layout!=layouts[0] for layout in layouts):
            raise ValueError('selected requirements need separate artifact ownership milestones')
        artifact_layout=layouts[0] if layouts else None
        if artifact_layout:
            owned={a['path'] for g in acceptance.get('goals',())
                   for a in g.get('milestone_contract',{}).get('design',{}).get('artifacts',[])}
            proposed=[artifact_layout.get('source'),artifact_layout.get('test'),
                      *[a['path'] for a in artifact_layout.get('support',[])]]
            if {p.casefold() for p in owned}.intersection(p.casefold() for p in proposed if isinstance(p,str)):
                raise ValueError('new milestone cannot replace an existing artifact owner; repair the existing node')

        def patches(packet, error):
            paths=[]
            for field in error.fields:
                parts=field.split('/')
                if parts[0] in {'semantic_goal','public_behavior','acceptance_intent'}:
                    continue
                # The compiler must identify a semantic leaf before local
                # correction can touch an already populated container.
                path=[int(p) if p.isdigit() else p for p in parts]
                node=packet
                try:
                    for part in path:node=node[part]
                except (KeyError,IndexError,TypeError):node=None
                metadata_list=bool(path[0]=='fields' and len(path)>=3 and path[-1]=='consumers')
                if not isinstance(node,(dict,list)) or (metadata_list and isinstance(node,list)):paths.append(path)
            if not paths:raise ContractError('MILESTONE_REDECISION_REQUIRED', details={
                'original_proposal_retained':True,'original_error':error.as_dict()})
            return {'allowed_paths':paths,'immutable_paths':[['semantic_goal'],['public_behavior'],['acceptance_intent']]}

        compiled, completion, stats = exchange(self.client, self.config,
            system='You are the existing project Planner in MILESTONE_MODE. Declare the selected public scope, including the whole project when appropriate. Return exactly eight fields: semantic_goal, public_behavior, operations (nonempty array of objects), fields (object mapping field names to definitions, NOT an array), failure_semantics (object mapping exception names to policies, NOT an array), persistence, concurrency, acceptance_intent. semantic_goal, public_behavior, persistence and concurrency are nonempty strings. Each operation has exactly name (Python symbol), kind (function or class), parameters, returns, behavior, failures (array of declared exception names), idempotency, ordering. parameters, returns, behavior, idempotency and ordering must be nonempty; describe absence explicitly in words, not false/null/empty containers. Each field definition has type, required boolean, consumers (array of public operation names). Each failure_semantics policy has exactly behavior (nonempty string) and base (declared public exception or standard exception; never itself; empty string for an existing built-in exception). acceptance_intent is a nonempty array of observable conditions. Follow the granularity explicitly required by current_requirements: when it requests one aggregate acceptance intent, return EXACTLY ONE array item expressing a conjunction of all public behaviors and negative cases for this milestone. Keep every requirement in that item and the full public_behavior/operations; do not omit conditions to shorten it. Do not fragment a requested aggregate into one array item per operation or error case, as each item becomes a separate goal binding. This applies only to the new declaration; never merge or remove previously admitted goals or evidence. Never generate IDs, paths, hashes, checker/test bindings, schema versions, implementation or self-verification. The compiler generates mechanical bindings. Preserve the entire selected public requirement, including its CLI or other interfaces; do not silently narrow it. Give public semantics only, no hidden reasoning.',
            context=public, snapshot=TableSnapshot({'mode':'MILESTONE_MODE'}), semantic_attempt_id=source,
            compiler=lambda packet,bound:compiler.compile(packet, source_ref=source,
                namespace=namespace, requirement_refs=requirement_refs, checker_ref=checker_ref, subject_ref=subject_ref,
                artifact_subject=artifact_subject,artifact_layout=artifact_layout),
            normalization={}, trace=self.protocol_trace, declaration=True,
            context_resolver=self.context_resolver, context_policy=self.context_policy,
            semantic_patch_policy=patches)
        return {'design':compiled[0], 'registry':compiled[1], 'compilation':compiled[2],
                'provider':{'model':completion.model,'request_id':completion.request_id,
                            'routing':dict(completion.routing)}, 'exchange':stats,
                'admission':'PROPOSAL_ONLY', 'acceptance':'NOT_EVALUATED'}

    def decide(self, context: AgentDecisionContext) -> AgentDecision:
        if self._explicit_context_resolver is None and (self.semantic_tables is not None or self.planner_mode == 'MILESTONE_MODE'):
            from cgkn.protocol.adaptive_context import public_context_view
            _,self.context_resolver=public_context_view(context.as_dict(),inline_small=True)
        if self.planner_mode == 'MILESTONE_MODE':
            if not context.project_intent or not context.goal_acceptance:
                raise ValueError('MILESTONE_MODE requires frozen intent and independent acceptance')
            view = context.goal_acceptance
            if view.get('uncovered_must') and all(g['verdict']=='VERIFIED' for g in view.get('goals',())):
                return self._next_milestone(context)
        if self.semantic_tables is not None:
            from cgkn.protocol.adapters import semantic_decide
            return semantic_decide(self,context)
        from cgkn.orchestration.leaf_contract import CONTRACT_SCHEMA
        raw_context = json.dumps({**context.as_dict(), **({} if getattr(self,'host_compiled_interface',False) else {'execution_leaf_contract_schema':CONTRACT_SCHEMA})}, ensure_ascii=False, sort_keys=True)
        from cgkn.protocol.adaptive_context import public_context_view
        from cgkn.protocol.exchange import complete_with_context
        schema=json.loads(json.dumps(self.decision_schema or AGENT_SCHEMA))
        if context.task_feedback.get('campaign'):
            schema['properties']['campaign_action'] = {'type':'object', 'required':['operation'],
                'properties': {'operation': {'enum':['WORK_ITEM','OBLIGATION','STOP','STRATEGY','EXPERIMENT','PROMOTE','ROLLBACK']}}}
        if context.goal_acceptance and self.allow_goal_plan and self.planner_mode != 'MILESTONE_MODE':
            schema["properties"]["goal_plan"]={"type":"object"}
        if self.require_decision_audit or context.task_feedback.get('capability_governance'):
            schema['required'].append('decision_audit')
            schema['properties']['decision_audit']={'type':'object','additionalProperties':False,'required':['expected_outcome'],'properties':{'alternatives_considered':{'type':'array','items':{'type':'string'}},'expected_outcome':{'type':'string'}}}
            schema['properties']['decision_audit']['properties'].update(requirement_refs={'type':'array','items':{'type':'string'}}, facts={'type':'array','items':{'type':'string'}}, expected_improvement={'type':'string'})
            schema['properties']['decision_audit']['properties']['capability_claim'] = {
                'type': 'object', 'additionalProperties': False,
                'properties': {'target_capability_id': {'type': 'string'}, 'target_gap_id': {'type': 'string'},
                    'strategy_capabilities': {'type': 'array', 'items': {'type': 'string'}},
                    'exploration_reason': {'type': 'string'}, 'exploration_budget': {'type': 'number', 'minimum': 0, 'description':'Zero or omission requests no exploration resources; actual exploration needs a positive budget and declared measure.'},
                    'exploration_measure': {'type': 'string'}}}
        if context.task_feedback.get('campaign', {}).get('context_adaptation'):
            audit_schema = schema['properties'].setdefault('decision_audit', {
                'type':'object', 'required':['expected_outcome'],
                'properties':{'expected_outcome':{'type':'string'}}})
            audit_schema['properties']['context_adaptation'] = {'type':'object'}
        if context.task_feedback.get('project_evidence'):
            audit_schema = schema['properties'].setdefault('decision_audit', {
                'type':'object', 'required':['expected_outcome'],
                'properties':{'expected_outcome':{'type':'string'}}})
            audit_schema['properties']['project_evidence'] = {'type':'object'}
        binding_constraint=getattr(self,'public_binding_constraint',None)
        if binding_constraint:
            schema.setdefault('allOf',[]).append(json.loads(json.dumps(binding_constraint)))
        public=json.loads(raw_context)
        public.setdefault('task_feedback',{})['action_interface']=action_interface(schema)
        public_context,context_resolver=public_context_view(public,inline_small=True)
        from cgkn.providers.gateway_client import GatewayCompletionError
        try:
            completion = complete_with_context(self.client, resolver=context_resolver, max_context_expansions=self.max_context_expansions, system="""你是 CGKN 组合 Agent。只决策经过验证的 CapabilityTree 编辑，以及是否运行、结束或升级。不得写文件、执行 shell/网络、更改项目目标、打包、交付，或暴露隐藏推理。只返回简洁的 JSON。
    request_run、finish、needs_escalation 三者必须有且仅有一个为 true，除非提供的上下文明确允许独立元数据提案。修复编辑需要 request_run=true、finish=false、needs_escalation=false。被拒绝的决策其编辑未生效；请依据验证反馈给出新决策。
    规范编辑语法是精确的：add_node 的 payload 为 {\"capability_ref\": str, \"parent_id\": str, \"depends_on\": [str], \"config\": object}；update_config 的 payload 为 {\"config\": object}；retry_node 的 payload 为 {}。执行器选择放在 config.executor_ref。新能力使用当前公开执行器接口，复用使用能力目录；不得杜撰别名或绝对路径。精确使用 capability_ref、depends_on、executor_ref；绝不用 capability、dependencies、tool、runner、model、command、instruction、target_file 或 file_path 替代。复合节点 capability_ref 为空且不能执行。 """ + self.execution_interface_instructions() + """ 选择满足当前结果与已授权效果的任意实现结构，包括整体产品交付。框架从不规定业务分解。执行成功不等于交付或目标验收。request_run 决策必须创建或保留至少一个可执行节点。""" + "\n" + self.additional_instructions, user=json.dumps(public_context,ensure_ascii=False), schema_name=self.decision_schema_name, schema=schema, config=self.config)
        except GatewayCompletionError as exc:
            document = getattr(exc, 'completed_response', None)
            if exc.category != 'schema_validation_failed' or exc.outcome_unknown or not isinstance(document, dict):
                raise
            text = document.get('output_text')
            if not isinstance(text, str):
                raise
            completion = ProviderCompletion(text, str(document.get('model') or 'UNKNOWN'),
                str(document.get('id') or ''), dict(document.get('usage') or {}),
                routing=dict(document.get('cgkn_model_identity') or {}))
            value, errors = {}, ()
            try:
                from jsonschema import Draft202012Validator
                value = parse_json_object(text)
                errors = list(Draft202012Validator(schema).iter_errors(value))
                reason = json.dumps([{'path':list(e.path),'message':e.message} for e in errors], ensure_ascii=False) if errors else str(exc)
            except ValueError as parse_error:
                reason = str(parse_error)
            rejection = AgentDecisionValidationError(ValueError(reason), completion)
            rejection.feedback.update(decision_failure_feedback(value,schema,'SCHEMA',errors=errors,reason=reason))
            rejection.feedback.update(rejection_identity(value,context,
                getattr(getattr(self,'session',None),'admission_policy',None).as_dict() if getattr(getattr(self,'session',None),'admission_policy',None) else None))
            rejection.feedback.update(category=exc.category, failure_domain='MODEL_OUTPUT',
                outcome_unknown=False, usage=dict(completion.usage), routing=dict(completion.routing))
            raise rejection from exc

        try:
            memory = getattr(self, 'campaign_memory', None)
            if memory is not None and memory.known_raw(completion.text, context.tree):
                raise ValueError('KNOWN_FAILED_ACTION: unchanged invalid payload and preconditions')
            self.last_provider_payload=parse_json_object(completion.text)
            if self.last_provider_payload.get('campaign_action') and memory is None:
                raise ValueError('CAMPAIGN_ACTION_REQUIRES_CAMPAIGN')
            value=self._normalize_decision(self.last_provider_payload,context)
            if (not self.allow_goal_plan or self.planner_mode == 'MILESTONE_MODE') and value.get('goal_plan'):raise ValueError('goal_plan is frozen; omit goal_plan, retain current acceptance contract')
            if self.require_decision_audit and not value.get('decision_audit'):raise ValueError('public decision_audit required: brief evidence and expected_outcome, no hidden reasoning')
            return parse_agent_decision(value, completion, raw_context)
        except (ValueError, TypeError, KeyError) as exc:
            # Transport errors remain outside this handler. No response repair.
            rejection=AgentDecisionValidationError(exc, completion)
            rejection.feedback.update(decision_failure_feedback(self.last_provider_payload,schema,'COMPILE',reason=str(exc),edit_index=getattr(exc,'edit_index',None)))
            if hasattr(exc,'field_path'):
                if getattr(exc,'absolute_field_path',False):
                    rejection.feedback['violations']=[{'field_path':list(exc.field_path),'reason':str(exc),
                        'actual':exc.actual,'rule':exc.rule}]
                for violation in rejection.feedback['violations']:
                    violation['field_path']=(list(exc.field_path) if getattr(exc,'absolute_field_path',False)
                        else ['edits',getattr(exc,'edit_index',0),*exc.field_path])
                    violation.update(actual=exc.actual,rule=exc.rule)
            rejection.feedback.update(rejection_identity(self.last_provider_payload,context,
                getattr(getattr(self,'session',None),'admission_policy',None).as_dict() if getattr(getattr(self,'session',None),'admission_policy',None) else None))
            raise rejection from exc

    def execution_interface_instructions(self):
        return 'Every executable leaf requires config.leaf_contract with schema_version=1.0, leaf_goal, task_kind, target_scope (bounded relative artifact paths), expected_delta for writes, acceptance (registered checker condition names), checker_ref, output_identity, effect_domains (each requires authorization), executor_ref and dependencies matching the node. Research requires source_refs and completion_criterion; tests require subject, expected_observation and pass_fail_rule.'

    @staticmethod
    def _normalize_decision(value, context):
        if isinstance(value, dict):
            edits = value.get("edits")
            if isinstance(edits, list):
                for item in edits:
                    if isinstance(item, dict) and isinstance(item.get("provenance"), str):
                        item["provenance"] = {"reason": item["provenance"]}
        return value

    def _next_milestone(self, context):
        """A bounded planning decision of this same Agent, not another loop.

        Only previously registered public requirements/checkers/subjects may
        be selected. The resulting plan still goes through ProjectSession and
        GoalAcceptance.propose/commit. Compilation never attests acceptance.
        """
        if not callable(self.protocol_trace):
            raise ValueError('milestone planning requires durable protocol trace')
        view = _thaw(context.goal_acceptance)
        available = [r for r in view['uncovered_must'] if all(
            view['obligations'].get(d,{}).get('verdict')=='VERIFIED'
            for d in view['requirements'][r].get('depends_on',[]))]
        checkers = list(view['checker_bindings'])
        if not available or not checkers:
            raise ValueError('milestone planning lacks registered public bindings')
        public = {'goal':context.goal, 'project_intent':_thaw(context.project_intent),
                  'uncovered_requirements':{r:view['requirements'][r] for r in available},
                  'checker_keys':checkers,
                  'verified_milestones':[{'id':g['id'],'acceptance':g['acceptance']}
                                         for g in view['goals']],
                  'failure_details':_thaw(context.failure_details),
                  'progress':_thaw(context.task_feedback.get('progress_receipt',{}))}
        schema = {'type':'object','additionalProperties':False,
                  'required':['requirement_refs','checker','reason_summary'],
                  'properties':{'requirement_refs':{'type':'array','minItems':1,'uniqueItems':True,'items':{'enum':available}},
                                'checker':{'enum':checkers},
                                'reason_summary':{'type':'string','minLength':1}}}
        raw=json.dumps(public,ensure_ascii=False,sort_keys=True)
        from cgkn.protocol.exchange import complete_with_context
        from cgkn.protocol.adaptive_context import public_context_view
        resolver=self._explicit_context_resolver or public_context_view(context.as_dict())[1]
        completion=complete_with_context(self.client,resolver=resolver,system='Select an independently verifiable scope from registered uncovered public requirements, which may cover the whole product. Do not implement business code, invent checker bindings or assert success. Return the selected bindings and a brief public reason; no hidden reasoning.',
            user=raw,schema_name='cgkn_next_milestone',schema=schema,config=self.config)
        trace={'kind':'MILESTONE_SELECTION','decision_number':context.decision_number,
               'context':public,'raw_response':completion.text,'model':completion.model,
               'request_id':completion.request_id,'usage':dict(completion.usage),
               'routing':dict(completion.routing),'provider_attempts':completion.attempts}
        try:
            from jsonschema import Draft202012Validator
            selection=parse_json_object(completion.text)
            errors=list(Draft202012Validator(schema).iter_errors(selection))
            if errors: raise ValueError('; '.join(e.message for e in errors))
            for requirement in selection['requirement_refs']:
                allowed=view['requirements'][requirement].get('checker_keys')
                if allowed is not None and selection['checker'] not in allowed:
                    raise ValueError('requirement is not bound to the selected independent checker')
        except (ValueError,TypeError) as exc:
            self.protocol_trace({**trace,'status':'REJECTED','error':str(exc)})
            raise AgentDecisionValidationError(exc,completion) from exc
        self.protocol_trace({**trace,'status':'ADMITTED_BINDINGS_ONLY','selection':selection})
        namespace=f'{context.project_id}/{context.run_id}/milestone/{context.decision_number}'
        proposal=self.declare_milestone(context,namespace=namespace,
            requirement_refs=selection['requirement_refs'],checker_ref=view['checker_bindings'][selection['checker']],
            artifact_subject=True)
        compilation=proposal['compilation']
        dependency_goals=self._milestone_dependencies(view,selection['requirement_refs'])
        dependency_artifacts=sorted({p for g in dependency_goals for p in g['subject_refs']})
        milestone_id=compilation['milestone_id']
        prior_goals=[{k:v for k,v in g.items() if k not in {'verdict','evidence','must'}} for g in view['goals']]
        prior_phases=[{k:v for k,v in p.items() if k!='acceptance'} for p in view['phases']]
        plan={'phases':prior_phases+[{'id':milestone_id,'outcome':proposal['design']['reason_summary'],
                                      'depends_on':sorted({g['phase_id'] for g in view['goals'] if g['id'] in {d['goal_id'] for d in dependency_goals}})}],
              'goals':prior_goals+[{'id':binding['acceptance_id'],'phase_id':milestone_id,
                  'requirement_refs':selection['requirement_refs'],'acceptance':binding['intent'],
                  'subject_refs':list(dict.fromkeys([*binding.get('subject_refs',[binding['object_ref']]),*dependency_artifacts])),
                  'checker':selection['checker'],'task_refs':[],
                  'milestone_contract':{'design':proposal['design'],'registry':proposal['registry'],
                                        'compilation':compilation,'dependency_artifacts':dependency_artifacts,
                                        'dependency_goal_ids':[g['goal_id'] for g in dependency_goals]}}
                                  for binding in compilation['test_binding_skeleton']]}
        calls=[{'model':completion.model,'request_id':completion.request_id,'usage':dict(completion.usage),
                'routing':dict(completion.routing),'attempts':completion.attempts},*proposal['exchange']['calls']]
        return AgentDecision('declare-'+milestone_id,'Declare next bounded milestone',selection['reason_summary'],
            (),False,False,False,'',{'calls':calls},hashlib.sha256(raw.encode()).hexdigest(),len(raw),plan,
            {'alternatives_considered':[],'expected_outcome':'Admit public contract; independent acceptance remains pending'})

    @staticmethod
    def _milestone_dependencies(view, requirement_refs):
        needed=set()
        def collect(requirement):
            for dependency in view['requirements'][requirement].get('depends_on',[]):
                if dependency not in needed:
                    needed.add(dependency);collect(dependency)
        for requirement in requirement_refs: collect(requirement)
        return [{'goal_id':g['id'],'subject_refs':g['subject_refs'],
                 'public_contract':g['milestone_contract']['registry'],
                 'artifact_design':g['milestone_contract']['design']}
                for g in view.get('goals',[]) if g['verdict']=='VERIFIED' and g.get('milestone_contract')
                and needed.intersection(g['requirement_refs'])]

    @staticmethod
    def _milestone_snapshot(context):
        """Compile numeric views from already admitted milestone contracts."""
        from cgkn.protocol.tables import planner_snapshot
        from cgkn.protocol.normalization import digest, ContractError
        from cgkn.protocol.compiler import TableSnapshot
        goals = _thaw(context.goal_acceptance.get('goals',()))
        pending = [g for g in goals if g['verdict']!='VERIFIED']
        # Retain the final contract for the terminal FINISH decision.
        from cgkn.protocol.context_pack import dependency_ready_goals,unresolved_effect_paths,task_readiness_projection
        unknown_paths=unresolved_effect_paths(context)
        selected = dependency_ready_goals(goals,unknown_paths) if pending else goals[-1:]
        if unknown_paths and not selected:
            raise ContractError('OUTCOME_UNKNOWN_REQUIRES_RECONCILE')
        contracts = {g['milestone_contract']['compilation']['milestone_id']:g['milestone_contract']
                     for g in selected if g.get('milestone_contract')}
        if not contracts:
            if any(g.get('milestone_contract',{}).get('dependency_goal_ids') for g in pending):
                raise ContractError('MILESTONE_DEPENDENCY_NOT_READY')
            raise ContractError('ADMITTED_MILESTONE_CONTRACT_REQUIRED')
        # A failed integration may implicate a verified dependency. Expose its
        # original owner contract, never a fresh implementation or a rewritten
        # acceptance predicate. Only authenticated, current tested subjects qualify.
        identities=context.goal_acceptance.get('subject_identities',{})
        repair_paths={};repair_owners={};owner_rows=[]
        if context.goal_acceptance.get('evidence_mode')=='production_provenance':
            for failed in selected:
                evidence=failed.get('evidence') or {}
                if (failed.get('verdict')!='FAILED' or not evidence.get('receipt_hash')
                        or not evidence.get('node_id') or not evidence.get('attempt_id')
                        or evidence.get('provenance',{}).get('status')!='TRUSTED'):
                    continue
                failed_contract=failed.get('milestone_contract',{})
                subjects=evidence.get('subjects',{})
                bound={p for p in failed_contract.get('dependency_artifacts',[])
                       if p in failed.get('subject_refs',[]) and subjects.get(p)
                       and subjects[p]==identities.get(p)}
                for owner in goals:
                    if (owner['id'] not in failed_contract.get('dependency_goal_ids',[])
                            or owner.get('verdict')!='VERIFIED' or not owner.get('milestone_contract')):
                        continue
                    contract=owner['milestone_contract']
                    artifacts=[a for a in contract['design']['artifacts'] if a['path'] in bound]
                    if not artifacts:continue
                    key=contract['compilation']['milestone_id']
                    repair_owners[key]=contract
                    for artifact in artifacts:
                        path=artifact['path']
                        repair_paths.setdefault(failed['id'],set()).add(path)
                        owner_rows.append({'owner_goal_id':owner['id'],'path':path,
                            'subject_identity':subjects[path],'failed_goal_id':failed['id'],
                            'failure_receipt_hash':evidence['receipt_hash']})
        all_contracts={**repair_owners,**contracts}
        declarations = [a for c in contracts.values() for a in c['design']['artifacts']]
        repair_scope={p for paths in repair_paths.values() for p in paths}
        seen={a['path'] for a in declarations}
        for contract in repair_owners.values():
            for artifact in contract['design']['artifacts']:
                if artifact['path'] in repair_scope and artifact['path'] not in seen:
                    declarations.append(artifact);seen.add(artifact['path'])
        documents = [c['registry'] for c in all_contracts.values()]
        registry = {**documents[0], 'entries':[e for d in documents for e in d['entries']]}
        failures=[]
        for goal in selected:
            evidence=goal.get('evidence')
            if goal['verdict']!='FAILED' or not evidence: continue
            paths=[a['path'] for a in goal['milestone_contract']['design']['artifacts']]
            paths=sorted(set(paths)|repair_paths.get(goal['id'],set()))
            targets=[n.id for n in context.tree.nodes
                     if n.config.get('leaf_contract',{}).get('task_kind') in {'IMPLEMENTATION','REPAIR'}
                     and set(n.config['leaf_contract']['target_scope']).intersection(paths)]
            failures.append({'acceptance_id':goal['id'],'failure_domain':'business',
                'artifact_paths':paths,'target_leaf_refs':targets,'expected':goal['acceptance'],
                'actual':{'verdict':'FAILED','root_cause':'UNRESOLVED',
                          **({'public_reason':evidence['reason']} if evidence.get('reason') else {})},
                'failure_code':'INDEPENDENT_ACCEPTANCE_FAILED',
                'object_identity':evidence.get('subjects'),
                'evidence_refs':[{'path':f"attempts/{evidence['node_id']}/{evidence['attempt_id']}.json",
                                  'receipt_hash':evidence['receipt_hash']}],
                'authority':'current independent GoalAcceptance verdict; no inferred business cause'})
        from cgkn.protocol.repair import execution_repair_history
        snapshot = planner_snapshot(context,declarations,action_version=2,
            public_contract_registry=registry,
            public_contract_registry_ref='goal_acceptance.json:milestone_contract:'+digest(registry),
            context_raw_ref=f'agent/context-{context.decision_number:02d}.json',
            repair_context={'failures':failures,'previous_repair_attempts':execution_repair_history(context)})
        document = snapshot.document
        from cgkn.adapters.veriarbor.verification_adapter import goal_verification_keys
        document['verification_dedup']=goal_verification_keys(context.goal_acceptance)
        document['dependency_owner_repairs']=owner_rows
        document['dependency_owner_repair_policy']='Only current authenticated failed-integration subjects are exposed. Repair the existing owner with explicit evidence and its original contract; do not bypass it with a new writer or runtime monkeypatch. Unrelated subjects and owner tests remain read-only unless independently covered. This changes no acceptance verdict. Successful integration-source producers may be selected as bounded read dependencies where needed; preserve the original owner public contract.'
        document['verified_frontier']=[g['id'] for g in goals if g.get('verdict')=='VERIFIED']
        document['task_readiness']=task_readiness_projection(goals,context.goal_acceptance.get('subject_identities',{}),unknown_paths)
        document['progress_policy']='SEMANTIC_STRATEGY_V1'
        document['strategy_constraints']=_thaw(context.failure_details.get('continuation_requirements',{}).get('strategy_constraints',[]))
        document['repair_strategy_instruction']='Before repair or strategy switch, strategy must contain a problem field PLUS at least TWO distinct named implementation-mechanism dimensions at the TOP LEVEL (at least THREE keys total). A two-key problem/mechanism object is invalid. Choose meaningful dimensions such as data_ownership and update_boundary; do not use prompt/code/rationale/timestamp padding. Supply hypothesis={previous, falsifying_evidence:[exact current bound failure-ref objects], new, expected_novel_delta}. Same mechanism and unchanged evidence cannot authorize a repeated failed attempt.'
        bound_capabilities=[]
        bindings=context.goal_acceptance.get('checker_bindings',{})
        identities=context.goal_acceptance.get('subject_identities',{})
        document['artifact_readiness']=[{'path':a['path'],
            'materialized':bool(identities.get(a['path'])),
            'current_identity':identities.get(a['path']),
            'new_writer_allowed':not bool(identities.get(a['path'])),
            'purpose':a['purpose']} for a in declarations]
        # Existing admitted milestone dependency bindings grant bounded reads,
        # not writes or a second execution/dependency authority.
        all_goals={g['id']:g for g in goals}
        document['milestone_dependency_inputs']={}
        for contract in all_contracts.values():
            dependency_paths=contract.get('dependency_artifacts',[])
            dependency_ids=contract.get('dependency_goal_ids',[])
            unresolved=[gid for gid in dependency_ids if all_goals.get(gid,{}).get('verdict')!='VERIFIED']
            covered={p for gid in dependency_ids for p in all_goals.get(gid,{}).get('subject_refs',[])}
            unavailable=sorted(p for p in dependency_paths if p not in covered or not identities.get(p))
            for artifact in contract['design']['artifacts']:
                document['milestone_dependency_inputs'][artifact['path']]={
                    'subjects':{p:identities.get(p) for p in dependency_paths},
                    'unresolved_goal_ids':unresolved,'unavailable_paths':unavailable}
        document['acceptance_readiness']=[]
        ready_goals=set()
        for goal_index,goal in enumerate(selected):
            contract=goal.get('milestone_contract',{})
            required={a['path'] for a in contract.get('design',{}).get('artifacts',[])}
            required.update(goal['subject_refs'])
            missing=sorted(p for p in required if not identities.get(p))
            document['acceptance_readiness'].append({'goal_index':goal_index,'missing_artifacts':missing,
                'ready':not missing,'instruction':'Materialize missing declared artifacts before independent acceptance; existence is not business verification.'})
            if not missing:ready_goals.add(goal['id'])
        for capability in document['capabilities']:
            if capability['executor_ref'] not in bindings.values():
                bound_capabilities.append(capability)
                continue
            for goal in selected:
                if goal['id'] in ready_goals and bindings.get(goal['checker']) == capability['executor_ref']:
                    bound_capabilities.append({**capability,
                        'config':{**capability.get('config',{}),'goal_id':goal['id']},
                        'description':capability.get('description','')+' Independent acceptance: '+str(goal['acceptance'])})
        document['capabilities']=bound_capabilities
        # Current checker nodes get their exact registered goal binding from
        # the compiler. Never ask the model to invent IDs/config envelopes.
        document['goals'] = [g for g in document['goals'] if g['goal_id'] in {x['id'] for x in selected}]
        return TableSnapshot(document)
