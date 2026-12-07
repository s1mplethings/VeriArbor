"""Existing portable Component executor, wired above the package adapter."""
import hashlib
import json
from pathlib import Path
from veriarbor.block import Block
from cgkn.execution.file_actions import BoundedFileActions, relative_files

def validate_ports(ports, values):
    from jsonschema import Draft202012Validator
    if not isinstance(values,dict) or set(values)-{p.port_id for p in ports}:
        raise ValueError('undeclared component ports')
    result=dict(values)
    for port in ports:
        if port.evidence_policy:
            raise ValueError('this stdio adapter requires an explicit adapter for evidence-bearing ports')
        if port.port_id not in result:
            if port.required:raise ValueError('missing required port: '+port.port_id)
            result[port.port_id]=json.loads(port.default_json)
        Draft202012Validator.check_schema(port.contract.schema)
        Draft202012Validator(port.contract.schema).validate(result[port.port_id])
    return result


class PortableComponentExecutor:
    """Thin data adapter: DAGRunner owns staging, effects, commit and acceptance."""
    from cgkn.execution.contracts import ExecutorDescriptor
    descriptor=ExecutorDescriptor('local.component@1','portable_component',('*',),
        ('filesystem.read','filesystem.write','process.execute'))

    def __init__(self, root, packages, context, adapters=None):
        self.candidate_root=Path(root).resolve()
        self.packages=packages
        self.context=dict(context)
        self.adapters=dict(adapters or {})
        self.resource_claims={'workspace:'+str(self.candidate_root):'write'}

    def in_candidate_workspace(self, directory):
        from copy import copy
        worker=copy(self);worker.live_root=self.candidate_root;worker.candidate_root=Path(directory).resolve()
        return worker

    def interface(self, cfg):
        from veriarbor.port import Port
        from veriarbor.contract import Contract
        from veriarbor.effects import EffectContract
        if cfg.get('package_identity'):
            packet,block,_=self.packages.resolve(cfg['package_identity'],self.context)[cfg['package_identity']]
            if packet.get('invocation',{}).get('protocol')!='python-json-stdio@1':
                raise ValueError('source-only package has no declared executable adapter')
            return block.input_ports,block.output_ports,block.effect_contract
        raw=cfg.get('interface',{})
        if not isinstance(raw,dict) or set(raw)!={'input_ports','output_ports','effect_contract'}:
            raise ValueError('new component interface requires input_ports, output_ports and effect_contract objects')
        if not isinstance(raw['effect_contract'],dict) or 'external_effects' not in raw['effect_contract']:
            raise ValueError('component effect_contract must be an object with external_effects')
        def ports(direction):
            rows=raw[direction+'_ports']
            if not isinstance(rows,list) or not rows:
                raise ValueError('component '+direction+' ports must be a nonempty list')
            for p in rows:
                if (not isinstance(p,dict) or not {'port_id','version','direction','contract'} <= set(p)
                        or not isinstance(p['contract'],dict)):
                    raise ValueError('component '+direction+' ports require port_id, version, direction and contract objects; got '+repr(p)[:240])
            values=tuple(Port(**{**p,'contract':Contract(**p['contract'])}) for p in rows)
            if len({p.port_id for p in values})!=len(values) or any(p.direction!=direction for p in values):
                raise ValueError('ambiguous declared component ports')
            return values
        return ports('input'),ports('output'),EffectContract(**raw['effect_contract'])

    def adapter(self, name, producer, consumer):
        from veriarbor.adapter import Adapter
        row=self.adapters.get(name)
        if row is None:raise ValueError('adapter is not operator-declared; allowed='+str(sorted(self.adapters)))
        if not all(self.context.get(k)==v for k,v in row.get('applicability',{}).items()):
            raise ValueError('adapter applicability does not match current context')
        # The operator declares the exact endpoints and rule, never the Worker.
        if row.get('source_semantic')!=producer.contract.semantic or row.get('target_semantic')!=consumer.contract.semantic:
            raise ValueError('adapter semantic endpoints mismatch')
        return Adapter(name,producer,consumer,renames=tuple(row.get('renames',())),
            defaults_json=json.dumps(row.get('defaults',{})),semantic_mapping=tuple(row.get('semantic_mapping',())),
            certificate_ref=row.get('validation_ref'),numeric_scale=row.get('numeric_scale'))

    def compile(self, cfg, node, dependencies, workspace, *, declarations=None):
        from cgkn.orchestration.leaf_contract import build_leaf_contract
        from cgkn.execution.file_actions import writable_path
        from dataclasses import asdict
        from veriarbor.compatibility import connect_ports,PortCompatibility
        declarations=declarations or {}
        if bool(cfg.get('package_identity'))==bool(cfg.get('implementation_node')):
            raise ValueError('choose imported package_identity OR a declared implementation_node')
        inputs,outputs,effects=self.interface(cfg)
        if set(effects.external_effects)-{'local_process'} or any(p.evidence_policy for p in (*inputs,*outputs)):
            raise ValueError('this adapter supports local process and value ports; other effects/evidence require an explicit adapter')
        paths=list(cfg.get('output_paths',{}).values())
        if set(cfg.get('output_paths',{}))!={p.port_id for p in outputs}:
            raise ValueError('every output port requires an explicit destination')
        relative_files(paths)
        if len(set(paths))!=len(paths) or not paths:raise ValueError('distinct output destinations required')
        reads={}
        if cfg.get('package_identity'):
            closure=self.packages.resolve(cfg['package_identity'],self.context)
            for identity,(_,_,contents) in closure.items():
                for name,raw in contents.items():
                    relative='inputs/components/'+identity+'/'+name
                    source=BoundedFileActions(workspace)._path(relative);digest=hashlib.sha256(raw).hexdigest()
                    if not source.is_file() or hashlib.sha256(source.read_bytes()).hexdigest()!=digest:
                        raise ValueError('imported implementation input missing or changed')
                    reads[relative]=digest
        else:
            owner=cfg['implementation_node'];source=declarations.get(owner,{})
            from cgkn.orchestration.leaf_contract import WRITING
            writing=source.get('leaf_contract',{}).get('task_kind') in WRITING
            if owner not in dependencies or not (writing or source.get('executor_ref')=='llm.cheap@1'):
                raise ValueError('implementation_node must name a declared artifact-producing dependency with a writing contract')
            relative_files([cfg.get('entrypoint')])
            contract=source.get('leaf_contract',{'target_scope':source.get('target_paths',[]),'component_roots':source.get('component_roots',[])})
            if not cfg['entrypoint'].endswith('.py') or not writable_path(contract,cfg['entrypoint']):
                raise ValueError('entrypoint must be a Python file in the producer component scope')
        literals=cfg.get('inputs',{});bindings=cfg.get('bindings',{})
        if not isinstance(literals,dict) or not isinstance(bindings,dict):raise ValueError('inputs and bindings must be objects')
        if set(literals)&set(bindings):raise ValueError('duplicate input binding')
        declared={p.port_id:p for p in inputs}
        if (set(literals)|set(bindings))-set(declared):raise ValueError('unknown input port')
        checked={}
        for port,binding in bindings.items():
            if (set(binding)-{'node_id','port_id','adapter_id'} or not {'node_id','port_id'}<=set(binding)
                    or binding['node_id'] not in dependencies):
                raise ValueError('binding requires declared dependency node_id and output port_id; optional operator adapter_id')
            source=declarations.get(binding['node_id'])
            if source is None:raise ValueError('producer declaration missing; declare it in this proposal or use an existing node')
            _,produced,_=self.interface(source)
            producer=next((p for p in produced if p.port_id==binding['port_id']),None)
            if producer is None:raise ValueError('unknown producer output port; allowed='+str([p.port_id for p in produced]))
            adapter=self.adapter(binding['adapter_id'],producer,declared[port]) if binding.get('adapter_id') else None
            if connect_ports(producer,declared[port],adapter)==PortCompatibility.BREAKING:
                raise ValueError('incompatible port schema or semantics: '+producer.contract.semantic+' -> '+declared[port].contract.semantic+'; choose a declared adapter or change the interface explicitly')
            checked[port]={'source':asdict(producer),'target':asdict(declared[port]),'source_fingerprint':producer.fingerprint,
                'adapter_rule':self.adapters.get(binding.get('adapter_id'))}
        validate_ports(tuple(p for p in inputs if p.port_id not in bindings),literals)
        from veriarbor.model import stable_hash
        boundary=[stable_hash(sorted((p.port_id,p.fingerprint) for p in inputs)),
                  stable_hash(sorted((p.port_id,p.fingerprint) for p in outputs)),effects.fingerprint]
        cfg={**cfg,'portable_boundary_hashes':boundary,'port_bindings':checked,
             'input_paths':[str(Path(workspace)/name) for name in reads]}
        leaf=build_leaf_contract(goal=cfg['goal'],kind='IMPLEMENTATION',scope=paths,
            acceptance=['local-artifacts'],checker='files',output_identity=node,
            effect_domains=['filesystem','local_process'],executor=self.descriptor.executor_ref,
            dependencies=dependencies,expected_delta='Produce declared component output ports',
            read_scope=list(reads),read_subjects=reads,atomic_component=True,
            portable_output_contracts={cfg['output_paths'][p.port_id]:asdict(p) for p in outputs})
        return cfg,leaf

    def implementation(self, cfg, request):
        """Resolve a planned implementation only after the existing DAG commits it."""
        if cfg.get('package_identity'):
            return cfg['package_identity'],self.packages.resolve(cfg['package_identity'],self.context)
        from cgkn.runtime.node_authority import ExecutionAuthority
        from cgkn.execution.node_effects import guard_effect
        from veriarbor.variant import Variant
        owner=cfg['implementation_node']
        result=self.packages.store.load_result(request.project_id,request.run_id,owner)
        authority=ExecutionAuthority(self.packages.store,request.project_id,request.run_id)
        receipt=authority.validate_receipt(result.metadata['node_commit_receipt_id'])
        original=Path(self.live_root if hasattr(self,'live_root') else self.candidate_root)
        committed=self.packages.committed_artifacts(receipt,authority,workspace=original)
        artifacts={name:item['sha256'] for name,item in committed.items()}
        if cfg['entrypoint'] not in artifacts:raise ValueError('producer has not committed the declared entrypoint')
        inputs,outputs,effects=self.interface(cfg)
        block=Block('component:'+owner,receipt.capability_id,inputs,outputs,effects,
            (Variant(receipt.receipt_id,tuple(artifacts.items())),),receipt.receipt_id)
        guard_effect(request,'PERSISTENT_LIBRARY_WRITE')
        packet=self.packages.export(block=block,artifact_paths={n:item['path'] for n,item in committed.items()},receipt_id=receipt.receipt_id,
            authority=authority,entrypoint=cfg['entrypoint'],dependencies={},applicability=self.context,
            invocation={'protocol':'python-json-stdio@1','input_semantics':cfg['goal'],'error_semantics':'Nonzero exit or invalid output rejects candidate'})
        closure=self.packages.resolve(packet['identity'],self.context)
        for identity,(_,_,contents) in closure.items():
            for name,raw in contents.items():
                path=BoundedFileActions(self.candidate_root)._path('inputs/components/'+identity+'/'+name)
                path.parent.mkdir(parents=True,exist_ok=True)
                if path.exists() and path.read_bytes()!=raw:raise ValueError('candidate implementation identity changed')
                path.write_bytes(raw)
        return packet['identity'],closure

    def execute(self, request):
        from dataclasses import replace
        from cgkn.execution import BlockStatus,ExecutionError,ExecutionErrorCode
        from cgkn.executors.local import CommandExecutor
        from cgkn.execution.node_effects import guard_effect
        import sys
        from jsonschema.exceptions import ValidationError,SchemaError
        cfg=request.task_context.as_dict()['node_config']
        from cgkn.execution import BlockExecutionResult
        def failure(message, *, unknown=False, observed=None):
            return BlockExecutionResult(project_id=request.project_id,run_id=request.run_id,
                attempt_id=request.attempt_id,node_id=request.node_id,executor_ref=request.executor_ref,
                status=BlockStatus.BLOCKED if unknown else BlockStatus.FAILED,
                outputs={'process_observation':observed or {}},
                error=ExecutionError(ExecutionErrorCode.CONTRACT_ERROR,message,{'outcome_unknown':unknown}),retryable=False)
        try:
            package_identity,closure=self.implementation(cfg,request)
            packet,block,_=closure[package_identity]
            if (packet.get('invocation',{}).get('protocol')!='python-json-stdio@1' or
                    set(block.effect_contract.external_effects)-{'local_process'}):
                raise ValueError('unsupported component invocation or effects')
            if list(block.boundary_hashes)!=list(cfg['portable_boundary_hashes']):
                raise ValueError('component boundary identity changed; explicit adapter or new admission required')
            subjects={'inputs/components/'+identity+'/'+name:hashlib.sha256(raw).hexdigest()
                for identity,(_,_,contents) in closure.items() for name,raw in contents.items()}
            for name,digest in subjects.items():
                raw=BoundedFileActions(self.candidate_root)._path(name).read_bytes()
                if hashlib.sha256(raw).hexdigest()!=digest:raise ValueError('candidate implementation identity changed')
            values=request.as_dict()['input_values']
            for port,binding in cfg.get('bindings',{}).items():
                producer=request.task_context.as_dict()['dependency_results'][binding['node_id']]
                expected=cfg['port_bindings'][port]
                if producer.get('port_contracts',{}).get(binding['port_id'])!=expected['source_fingerprint']:
                    raise ValueError('actual producer port identity differs from admitted declaration')
                value=producer['ports'][binding['port_id']]
                if binding.get('adapter_id'):
                    from veriarbor.port import Port
                    from veriarbor.contract import Contract
                    from veriarbor.model import stable_hash
                    if stable_hash(self.adapters.get(binding['adapter_id']))!=stable_hash(expected['adapter_rule']):raise ValueError('adapter changed; new admission required')
                    def decode(raw):return Port(**{**raw,'contract':Contract(**raw['contract'])})
                    value=self.adapter(binding['adapter_id'],decode(expected['source']),decode(expected['target'])).transform(value)
                values[port]=value
            values=validate_ports(block.input_ports,values)
            entry=BoundedFileActions(self.candidate_root)._path('inputs/components/'+packet['identity']+'/'+packet['entrypoint'])
            payload={'inputs':values,'dependencies':{name:{'root':'inputs/components/'+identity,
                'entrypoint':closure[identity][0]['entrypoint']} for name,identity in packet['dependencies'].items()}}
            context=replace(request.task_context,node_config={'command':[sys.executable,'-E','-s','-X','utf8',str(entry)],
                'cwd':'.','stdin_text':json.dumps(payload,ensure_ascii=False),'text_encoding':'utf-8'})
            result=CommandExecutor(self.candidate_root).execute(replace(request,task_context=context))
            if result.status is BlockStatus.TIMED_OUT:
                return failure('component subprocess requires outcome reconciliation',unknown=True,observed=result.as_dict())
            if not result.succeeded:return replace(result,retryable=False)
            for name,digest in subjects.items():
                if hashlib.sha256(BoundedFileActions(self.candidate_root)._path(name).read_bytes()).hexdigest()!=digest:
                    raise ValueError('component mutated immutable input')
            ports=validate_ports(block.output_ports,json.loads(result.outputs['stdout']))
            guard_effect(request,'PERSISTENT_ARTIFACT_WRITE')
            for port,name in cfg['output_paths'].items():
                path=BoundedFileActions(self.candidate_root)._path(name)
                path.parent.mkdir(parents=True,exist_ok=True)
                path.write_text(json.dumps(ports[port],ensure_ascii=False,sort_keys=True),encoding='utf-8')
            return replace(result,outputs={'ports':ports,'package_identity':packet['identity'],
                'boundary_hashes':list(block.boundary_hashes),'port_contracts':{p.port_id:p.fingerprint for p in block.output_ports},'process_observation':result.as_dict()['outputs']},
                metadata={**result.metadata,'qualification':'INDEPENDENT_ACCEPTANCE_REQUIRED'})
        except (ValueError,OSError,KeyError,TypeError,ValidationError,SchemaError) as exc:
            return failure(str(exc))
