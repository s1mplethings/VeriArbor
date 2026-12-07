"""Portable candidates use FileRunStore; import never grants PASS or execution."""
import hashlib
import json
from pathlib import Path
from veriarbor.block import Block
from veriarbor.component_package import pack, unpack
from cgkn.execution.file_actions import BoundedFileActions


class ComponentPackages:
    def __init__(self, store, project_id, run_id):
        self.store,self.project_id,self.run_id=store,project_id,run_id
        self.root=store.run_dir(project_id,run_id)/'component_packages'

    def committed_artifacts(self, receipt, authority, *, workspace=None):
        """Map public names to the immutable bytes bound by the existing receipt."""
        receipt=authority.validate_receipt(receipt.receipt_id)
        if receipt.run_id != authority.run_id:
            authority = authority._inherited_authority(receipt.receipt_id)
        result=authority.store.load_result(authority.project_id,authority.run_id,receipt.node_id)
        if result.metadata.get('node_commit_receipt_id')!=receipt.receipt_id:
            raise ValueError('implementation receipt is not the current node result')
        return self._artifact_bytes(receipt,authority,result,workspace=workspace)

    def observed_artifacts(self, result, authority, *, workspace):
        """Authenticate past published bytes for observation, never execution reuse."""
        receipt=authority._validate_historical_execution_result(result)
        return receipt,self._artifact_bytes(receipt,authority,result,workspace=workspace)

    def _artifact_bytes(self, receipt, authority, result, *, workspace=None):
        artifacts={}
        for name,item in result.as_dict()['metadata'].get('deliverable_check',{}).get('verified_artifacts',{}).items():
            immutable=authority.root/'staging'/receipt.permit_id/(hashlib.sha256(name.encode()).hexdigest()+'.artifact')
            if receipt.output_hashes.get(str(immutable))!=item['sha256']:
                raise ValueError('OUTPUT_BINDING_REJECT')
            if workspace is not None:
                live=BoundedFileActions(workspace)._path(name)
                if not live.is_file() or hashlib.sha256(live.read_bytes()).hexdigest()!=item['sha256']:
                    raise ValueError('published implementation changed since its receipt')
            artifacts[name]={'path':immutable,'sha256':item['sha256']}
        return artifacts

    def export(self, *, block, artifact_paths, receipt_id, authority, entrypoint, dependencies, applicability, invocation=None):
        receipt=authority.validate_receipt(receipt_id,capability_id=block.capability)
        if set(artifact_paths)!=dict(block.variant.artifacts).keys():raise ValueError('exact artifact mapping required')
        contents={}
        for name,source in artifact_paths.items():
            path=Path(source).resolve();raw=path.read_bytes();digest=hashlib.sha256(raw).hexdigest()
            if str(path) in receipt.output_hashes:
                authority.validate_receipt(receipt_id,output_path=str(path),output_hash=digest)
            else:
                result=authority.store.load_result(authority.project_id,authority.run_id,receipt.node_id)
                journal=authority.store.run_dir(result.project_id,result.run_id)/'publication_intents'/receipt.node_id/(result.attempt_id+'.json')
                publication=json.loads(journal.read_text(encoding='utf-8'))
                live=BoundedFileActions(publication['root'])._path(name)
                bound=self.committed_artifacts(receipt,authority,workspace=publication['root']).get(name)
                if path!=live or not bound or bound['sha256']!=digest:
                    raise ValueError('export path is not the published receipt-bound artifact')
            contents[name]=raw
        value=pack(block,contents,entrypoint=entrypoint,dependencies=dependencies,applicability=applicability,invocation=invocation)
        self.store.immutable_json(self.root/(value['identity']+'.json'),value)
        return value

    def import_candidate(self, value, *, context, dependencies):
        for name,identity in dependencies.items():
            if self.resolve(identity,context)[identity][1].block_id!=name:
                raise ValueError('dependency block identity mismatch')
        block,contents=unpack(value,available=dependencies,context=context)
        self.store.immutable_json(self.root/(value['identity']+'.json'),value)
        destination=self.root/value['identity']/'files'
        for name,raw in contents.items():
            path=BoundedFileActions(destination)._path(name)
            path.parent.mkdir(parents=True,exist_ok=True)
            if path.exists():
                if path.read_bytes()!=raw:raise ValueError('immutable imported artifact changed')
            else:
                with path.open('xb') as handle:handle.write(raw)
        return {'identity':value['identity'],'block':block.as_dict(),'entrypoint':value['entrypoint'],
                'input_paths':{name:str(destination/name) for name in contents},
                'dependency_identities':dependencies,'qualification':'NEEDS_REVALIDATION',
                'execution':'Agent must propose current-context nodes through normal admission'}

    def _roots(self):
        yield self.root
        if self.store.succession(self.project_id,self.run_id):
            for run_id in reversed(self.store.execution_lineage(self.project_id,self.run_id)[:-1]):
                yield self.store.run_dir(self.project_id,run_id)/'component_packages'

    def resolve(self, identity, context, *, visiting=None):
        if not isinstance(identity,str) or len(identity)!=64 or any(c not in '0123456789abcdef' for c in identity):
            raise ValueError('invalid package identity')
        visiting=set() if visiting is None else set(visiting)
        if identity in visiting:raise ValueError('cyclic package dependency')
        if len(visiting)>=32:raise ValueError('package dependency depth exceeded')
        visiting.add(identity)
        paths=(BoundedFileActions(root)._path(identity+'.json') for root in self._roots())
        path=next((candidate for candidate in paths if candidate.is_file()),None)
        if path is None:raise ValueError('COMPONENT_IMPLEMENTATION_MISSING: '+identity)
        if path.stat().st_size>12_000_000:raise ValueError('package envelope exceeds bound')
        value=json.loads(path.read_text(encoding='utf-8'))
        block,contents=unpack(value,available=value['dependencies'],context=context)
        if value['identity']!=identity:raise ValueError('package identity changed')
        closure={identity:(value,block,contents)}
        for name,child in value['dependencies'].items():
            resolved=self.resolve(child,context,visiting=visiting)
            if resolved[child][1].block_id!=name:raise ValueError('dependency block identity mismatch')
            closure.update(resolved)
            if len(closure)>32:raise ValueError('package dependency count exceeded')
        return closure

    def catalog(self, context):
        rows=[]
        identities={path.stem for root in self._roots() for path in root.glob('*.json')}
        for identity in sorted(identities):
            try:
                closure=self.resolve(identity,context)
                value,block,contents=closure[identity]
            except (ValueError,OSError,KeyError):continue
            rows.append({'identity':value['identity'],'block':block.as_dict(),
                'entrypoint':value['entrypoint'],'read_paths':['inputs/components/'+value['identity']+'/'+n for n in contents],
                'qualification':'NEEDS_REVALIDATION','dependencies':value['dependencies'],
                'invocation':value.get('invocation'),
                'executor_ref':'local.component@1' if value.get('invocation') else None})
        return rows

    def materialize_inputs(self, workspace, context):
        for row in self.catalog(context):
            _,_,contents=self.resolve(row['identity'],context)[row['identity']]
            for name,raw in contents.items():
                path=BoundedFileActions(workspace)._path('inputs/components/'+row['identity']+'/'+name)
                path.parent.mkdir(parents=True,exist_ok=True)
                if path.exists():
                    if path.read_bytes()!=raw:raise ValueError('imported input identity changed')
                else:
                    with path.open('xb') as handle:handle.write(raw)

