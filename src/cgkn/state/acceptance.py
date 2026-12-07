"""Versioned goal evidence in FileRunStore; execution status is not acceptance.

The controller supplies immutable requirements and trusted checker bindings.
Plans are Agent proposals. Check records must come from dispatched checker
receipts, never candidate files or producer statements.
"""
from __future__ import annotations

import hashlib
import json
from copy import deepcopy
from functools import wraps
from cgkn.artifacts.evidence_identity import identity

OBJECTIVE_DIMENSIONS = ('outcome', 'process')



def serialized_update(method):
    @wraps(method)
    def update(self, *args, **kwargs):
        with self.store.exclusive_file(self.root/'acceptance.lock',wait_seconds=10):
            self._reload()
            return method(self,*args,**kwargs)
    return update


def requirement_closure(requirements, refs):
    """Requirement depends_on denotes semantic dependency, not task scheduling.

    Include child obligations and transitive semantic prerequisites. Task DAG
    dependencies remain a separate execution/read dependency boundary.
    """
    result=set();pending=set()
    def visit(ref):
        if ref in pending or ref not in requirements:raise ValueError('invalid semantic requirement dependency')
        if ref in result:return
        pending.add(ref)
        for dep in (*requirements[ref].get('depends_on',()),*requirements[ref].get('children',())):visit(dep)
        pending.remove(ref);result.add(ref)
    for ref in refs:visit(ref)
    return sorted(result)


def normalize_requirements(values):
    import math
    result={}
    allowed={'must','description','children','operator','depends_on','weight','story_ref','source','revision','scope','observable_conditions','unknowns','refinement','objective'}
    for key,value in values.items():
        row={'must':True,'description':value} if isinstance(value,str) else deepcopy(value)
        if not isinstance(key,str) or not key or not isinstance(row,dict):raise ValueError('invalid requirement identity')
        if set(row)-allowed:raise ValueError('unknown requirement fields')
        if type(row.get('must')) is not bool or not isinstance(row.get('description'),str) or not row['description'].strip():
            raise ValueError('requirement needs must and description')
        if 'objective' in row and row['objective'] not in OBJECTIVE_DIMENSIONS:
            raise ValueError('requirement objective must be outcome or process')
        weight=row.get('weight',1)
        if type(weight) not in (int,float) or not math.isfinite(weight) or weight<0:raise ValueError('invalid requirement weight')
        if row.get('operator','AND') not in ('AND','OR'):raise ValueError('invalid requirement connective')
        for field in ('children','depends_on','scope'):
            if field in row and (not isinstance(row[field],list) or any(not isinstance(v,str) for v in row[field]) or len(set(row[field]))!=len(row[field])):
                raise ValueError('invalid requirement '+field)
        if 'source' in row and (not isinstance(row['source'],dict) or not isinstance(row['source'].get('path'),str) or not isinstance(row['source'].get('sha256'),str)):
            raise ValueError('invalid requirement source')
        result[key]=row
    requirement_closure(result,result)
    return result


def requirement_subject_refs(requirements,refs=None):
    names=set()
    for ref in requirement_closure(requirements,refs if refs is not None else requirements):
        row=requirements[ref]
        if not row.get('scope'):return ['workspace']
        names.update('subject/'+name for name in row['scope'])
        if row.get('source',{}).get('path'):names.add('subject/'+row['source']['path'])
    return sorted(names) if names and len(names)<=8 else ['workspace']


def requirement_gap_id(project, ref, requirement, goal):
    return 'requirement-evidence-'+identity([project, ref, requirement, goal])[:24]


class GoalAcceptance:
    def __init__(self, store, project_id, run_id, requirements, checkers, *, execution_mode='GOVERNED', execution_authority=None):
        from veriarbor.execution_authority import ExecutionMode
        self.execution_mode=ExecutionMode(execution_mode)
        if self.execution_mode=='LEGACY':
            from veriarbor.governance import require_legacy
            require_legacy(project_id=project_id,run_id=run_id)
            import warnings
            warnings.warn('LEGACY GoalAcceptance: no node receipt boundary',RuntimeWarning)
        self.store, self.project_id, self.run_id = store, project_id, run_id
        self.root = store.run_dir(project_id, run_id)
        if execution_authority is not None and (execution_authority.store is not store or
                execution_authority.project_id != project_id or execution_authority.run_id != run_id):
            raise ValueError('ACCEPTANCE_AUTHORITY_SCOPE_MISMATCH')
        self.execution_authority = execution_authority
        self.requirements = deepcopy(requirements)

        self.checkers = dict(checkers)

        import math

        for req in self.requirements.values():
            if 'objective' in req and req['objective'] not in OBJECTIVE_DIMENSIONS:
                raise ValueError('requirement objective must be outcome or process')

            weight = req.get('weight', 1)

            if isinstance(weight, bool) or not isinstance(weight, (int, float)) or not math.isfinite(weight) or weight < 0:

                raise ValueError('invalid requirement weight')

            if req.get('operator', 'AND') not in {'AND', 'OR'}:

                raise ValueError('invalid requirement connective')

        for key, req in self.requirements.items():

            if not isinstance(key, str) or not key or not isinstance(req.get('must'), bool):

                raise ValueError('requirement identity and explicit necessity required')

        seen, pending = set(), set()

        def validate_requirement(key):

            if key in pending or key not in self.requirements:

                raise ValueError('invalid requirement tree')

            if key in seen: return

            pending.add(key)

            children = self.requirements[key].get('children', [])

            if len(children) != len(set(children)): raise ValueError('duplicate child obligation')

            for child in children: validate_requirement(child)

            pending.remove(key); seen.add(key)

        for key in self.requirements: validate_requirement(key)

        visited_dependencies=set()

        def validate_dependencies(key,stack):

            if key in stack: raise ValueError('requirement dependency cycle')

            if key in visited_dependencies: return

            dependencies=self.requirements[key].get('depends_on',[])

            if (not isinstance(dependencies,list) or any(not isinstance(d,str) or d not in self.requirements for d in dependencies)

                    or len(dependencies)!=len(set(dependencies))):

                raise ValueError('invalid requirement dependencies')

            for dependency in dependencies: validate_dependencies(dependency,stack|{key})

            visited_dependencies.add(key)

        for key in self.requirements: validate_dependencies(key,set())

        path = self.root / 'goal_acceptance.json'
        self.data = store.load_document(project_id, run_id, 'goal_acceptance.json') or {
            'schema_version': '1.0', 'requirements': self.requirements, 'checker_bindings': self.checkers,
            'plans': [], 'checks': [], 'subjects': {},
        }
        if self.data.get('checker_bindings', self.checkers) != self.checkers:
            raise ValueError('checker binding change requires explicit new contract version')
        if self.data['requirements'] != self.requirements:
            raise ValueError('requirement change needs a new authorized run/version')

    def extend_requirements(self, additions, *, authority_reference, expected_identity=None, **kwargs):
        return self.change_requirements(additions=additions,authority_reference=authority_reference,
            expected_identity=expected_identity or identity(self.requirements),**kwargs)

    def save(self, *, render=True):
        self.store.save_document(self.project_id, self.run_id, 'goal_acceptance.json', self.data)
        if render:
            self.render()

    def revise_requirements(self, replacements, *, authority_reference, expected_identity, **kwargs):
        return self.change_requirements(replacements=replacements,authority_reference=authority_reference,
            expected_identity=expected_identity,**kwargs)

    @serialized_update
    def change_requirements(self, *, additions=None, replacements=None, authority_reference,
                            expected_identity, checker_versions=None, configuration_commit=None, render=True,
                            preserve_goal_conditions=None, checker_version_for=None):
        """Single user-change commit: conditions, config reference and history.

        The existing atomic GoalAcceptance document is the visibility boundary;
        immutable configuration records are prepared before this publication.
        """
        if not isinstance(authority_reference,str) or not authority_reference.strip():
            raise ValueError('requirement change requires explicit user authority reference')
        if expected_identity!=identity(self.requirements):raise ValueError('stale requirement revision')
        additions=deepcopy(additions or {});replacements=deepcopy(replacements or {})
        if set(additions)&set(self.requirements):raise ValueError('requirement extension must contain only new identities')
        if not set(replacements)<=set(self.requirements):raise ValueError('revision must address existing requirement identities')
        before=deepcopy(self.requirements);after=deepcopy(before)
        for key,row in replacements.items():
            if row is None:after.pop(key)
            else:
                if row.get('must') is not before[key]['must'] or row.get('story_ref')!=before[key].get('story_ref'):
                    raise ValueError('revision cannot silently alter story identity or necessity')
                after[key]=row
        after.update(additions);after=normalize_requirements(after)
        if not after or (after==before and configuration_commit is None):
            raise ValueError('revision must retain a nonempty changed goal or an authorized configuration commit')
        checker_versions=checker_versions or {}
        if set(checker_versions)-set(self.checkers) or any(not isinstance(v,str) or not v for v in checker_versions.values()):
            raise ValueError('invalid authorized checker version')
        preserved={} if preserve_goal_conditions is None else deepcopy(preserve_goal_conditions)
        if not isinstance(preserved,dict) or any(not isinstance(k,str) or not isinstance(v,str) for k,v in preserved.items()):
            raise ValueError('invalid explicit custom goal conditions')
        retained_conditions=set()
        plan=deepcopy(self.data['plans'][-1]) if self.data['plans'] else None
        if plan:
            def retained_fields(requirement):
                return {key:value for key,value in requirement.items() if key not in {'description','revision'}}

            goals=[]
            for goal in plan['goals']:
                before_refs=requirement_closure(before,goal['requirement_refs'])
                retained=[r for r in goal['requirement_refs'] if r in after]
                after_refs=requirement_closure(after,retained)
                if (set(before_refs)|set(after_refs)) & set(replacements):
                    try:old_condition=json.loads(goal['acceptance'])
                    except (ValueError,TypeError):old_condition=None
                    if (not isinstance(old_condition,dict) or set(old_condition)!=set(goal['requirement_refs'])
                        or any(old_condition[ref] not in (before[ref]['description'],before[ref]) for ref in goal['requirement_refs'])):
                        if preserved.get(goal['id']) != goal['acceptance']:
                            raise ValueError('custom goal condition requires explicit checker/goal contract revision')
                        if before_refs!=after_refs or any(retained_fields(before[ref])!=retained_fields(after[ref]) for ref in before_refs):
                            raise ValueError('cannot preserve a custom goal across changed requirement structure or subjects')
                        retained_conditions.add(goal['id'])
                    else:
                        goal['requirement_refs']=retained
                        if not retained:continue
                        goal['acceptance']=json.dumps({r:after[r] for r in retained},ensure_ascii=False,sort_keys=True)
                        goal['subject_refs']=requirement_subject_refs(after,retained)
                if checker_version_for is not None and goal['checker'] == 'root':
                    goal['checker_version']=checker_version_for(goal)
                elif goal['checker'] in checker_versions:
                    goal['checker_version']=checker_versions[goal['checker']]
                goals.append(goal)
            if additions and goals:
                template=next((g for g in goals if g['id']=='root'),goals[0])
                goals.append({**deepcopy(template),'id':'extension-'+identity(additions)[:16],
                    'requirement_refs':sorted(additions),'acceptance':json.dumps(additions,ensure_ascii=False,sort_keys=True),
                    'task_refs':[],'subject_refs':requirement_subject_refs(after,additions)})
                if checker_version_for is not None and goals[-1]['checker'] == 'root':
                    goals[-1]['checker_version']=checker_version_for(goals[-1])
            plan['goals']=goals;plan['revision']=len(self.data['plans'])+1
            if (self.root/'provenance_contract.json').exists() and plan['goals']!=self.data['plans'][-1]['goals']:
                raise ValueError('provenance-governed goal amendment requires its existing contract revision path')
        if retained_conditions != preserved.keys():
            raise ValueError('explicit custom goal conditions must match affected goals')
        next_data=deepcopy(self.data)
        next_data['requirements']=deepcopy(after)
        if after!=before:
            next_data.setdefault('requirement_revisions',[]).append({
                'previous_identity':expected_identity,'current_identity':identity(after),
                'previous_requirements':before,'replacements':replacements,'additions':additions,
                'authority_reference':authority_reference,
                **({'preserved_goal_conditions':preserved} if preserved else {})})
        if plan and (after!=before or any(a!=b for a,b in zip(plan['goals'],self.data['plans'][-1]['goals']))):
            next_data['plans'].append(plan)
        if configuration_commit is not None:
            next_data['configuration_commit']=deepcopy(configuration_commit)
        self.requirements=after;self.data=next_data
        self.save(render=render)

    def _reload(self):
        path=self.root/'goal_acceptance.json'
        data = self.store.load_document(self.project_id, self.run_id, 'goal_acceptance.json')
        if data is not None:
            if data.get('checker_bindings',self.checkers)!=self.checkers:
                raise ValueError('immutable acceptance bindings changed')
            if data['requirements']!=self.requirements:
                previous=self.data.get('requirement_revisions',[])
                revisions=data.get('requirement_revisions',[])
                candidate=deepcopy(self.requirements)
                if revisions[:len(previous)]!=previous:
                    raise ValueError('immutable acceptance bindings changed')
                for revision in revisions[len(previous):]:
                    if not revision.get('authority_reference') or revision.get('previous_identity')!=identity(candidate):
                        raise ValueError('immutable acceptance bindings changed')
                    additions=revision.get('additions',{})
                    if set(additions)&set(candidate):raise ValueError('immutable acceptance bindings changed')
                    candidate.update(deepcopy(additions))
                    for key,row in revision.get('replacements',{}).items():
                        if key not in candidate:raise ValueError('immutable acceptance bindings changed')
                        if row is None:candidate.pop(key)
                        else:candidate[key]=deepcopy(row)
                    if revision.get('current_identity')!=identity(candidate):
                        raise ValueError('immutable acceptance bindings changed')
                if candidate!=data['requirements']:raise ValueError('immutable acceptance bindings changed')
                self.requirements=candidate
            self.data=data

    def bind_successor(self, run_id, execution_authority):
        if (execution_authority.store is not self.store or execution_authority.project_id != self.project_id
                or execution_authority.run_id != run_id or not self.store.succession(self.project_id, run_id)):
            raise ValueError('ACCEPTANCE_SUCCESSION_REQUIRED')
        self.run_id = run_id
        self.root = self.store.run_dir(self.project_id, run_id)
        self.execution_authority = execution_authority
        self._reload()

    def propose(self, plan, tree):
        """Validate before committing either plan or executable tree."""
        checker_version_for = getattr(self, 'checker_version_for', None)
        if checker_version_for is not None:
            plan = deepcopy(plan)
            existing = {goal['id'] for goal in self.data['plans'][-1]['goals']} if self.data['plans'] else set()
            for goal in plan['goals']:
                if goal['id'] not in existing and goal['checker'] == 'root':
                    goal['checker_version'] = checker_version_for(goal)
        phases = {p['id']: p for p in plan['phases']}
        goals = {g['id']: g for g in plan['goals']}
        if len(phases) != len(plan['phases']) or len(goals) != len(plan['goals']):
            raise ValueError('duplicate phase or goal identity')
        previous = {g['id']: g for g in self.data['plans'][-1]['goals']} if self.data['plans'] else {}
        for gid, old in previous.items():
            if gid not in goals:
                raise ValueError('goals cannot disappear during re-planning')
            if any(goals[gid].get(key) != old.get(key) for key in ('requirement_refs','acceptance','checker','subject_refs','checker_version')):
                raise ValueError('goal conditions cannot be weakened by re-planning')
            before=old.get('milestone_contract');after=goals[gid].get('milestone_contract')
            if before != after:
                # Complete a layout-free additive observation from an already
                # admitted owner. Preserve every old field and all predicates;
                # retain the incomplete declaration in the prior plan revision.
                owners=[g.get('milestone_contract',{}) for g in previous.values()
                        if g.get('milestone_contract',{}).get('design')
                        and set(old['requirement_refs']) <= set(g['requirement_refs'])
                        and set(old['subject_refs']) <= set(g['subject_refs'])]
                if (not isinstance(before,dict) or 'design' in before
                        or not any(after == {**owner,**before} for owner in owners)):
                    raise ValueError('goal conditions cannot be weakened by re-planning')
        for g in goals.values():
            if len(g['requirement_refs']) != len(set(g['requirement_refs'])):
                raise ValueError('duplicate obligation mapping')
            if not g['acceptance'] or not g['subject_refs'] or g['phase_id'] not in phases:
                raise ValueError('goal needs condition, subject and phase')
            if not g['requirement_refs'] or not set(g['requirement_refs']) <= self.requirements.keys():
                raise ValueError('unknown goal requirement')
            if g['checker'] not in self.checkers:
                raise ValueError('unregistered checker; allowed keys: '+', '.join(sorted(self.checkers)))
            if not set(g['subject_refs']) <= self.data['subjects'].keys():
                raise ValueError('unknown subject identity; allowed keys: '+', '.join(sorted(self.data['subjects'])))
            if any(n not in tree.by_id for n in g.get('task_refs', [])):
                raise ValueError('unknown executable task')
            parent=g.get('parent_goal_id')
            if parent:
                chain={g['id']};cursor=parent
                while cursor:
                    if cursor in chain or cursor not in goals:raise ValueError('invalid near-goal hierarchy')
                    chain.add(cursor);cursor=goals[cursor].get('parent_goal_id')
                if not set(g['requirement_refs'])<=set(goals[parent]['requirement_refs']):
                    raise ValueError('near goal must preserve its parent outcome scope')
            if g.get('refinement'):
                from veriarbor.capability import growth_decision
                prior={}
                for historical_plan in self.data['plans']:
                    for historical_goal in historical_plan['goals']:
                        if set(historical_goal['requirement_refs']) & set(g['requirement_refs']):
                            for facet,facts in historical_goal.get('refinement',{}).items():prior.setdefault(facet,[]).extend(facts)
                for peer in goals.values():
                    if peer['id']==g['id']:break
                    if set(peer['requirement_refs']) & set(g['requirement_refs']):
                        for facet,facts in peer.get('refinement',{}).items():prior.setdefault(facet,[]).extend(facts)
                decision=growth_decision(aspect='meaning',operation='refine',refinement=g['refinement'],prior_refinement=prior)
                if g['id'] not in previous and not decision['information_candidates']:
                    raise ValueError('REFINEMENT_NO_NEW_FACTS: retained history already contains these facts')
                if not decision['executable']:raise ValueError('REFINEMENT_NOT_EXECUTABLE')
        visiting, visited = set(), set()
        def visit(pid):
            if pid in visiting: raise ValueError('phase dependency cycle')
            if pid in visited: return
            if pid not in phases: raise ValueError('unknown phase dependency')
            visiting.add(pid)
            for dep in phases[pid].get('depends_on', []): visit(dep)
            visiting.remove(pid); visited.add(pid)
        for pid in phases: visit(pid)
        # Checks inspect failed/unverified inputs. Do not impose acceptance as
        # an execution dependency: the existing DAG alone schedules actions.
        return deepcopy(plan)

    @serialized_update
    def commit(self, plan):
        version = deepcopy(plan)
        from .provenance import freeze_goal_bindings
        freeze_goal_bindings(self.store,self.project_id,self.run_id,version)
        version['revision'] = len(self.data['plans']) + 1
        self.data['plans'].append(version)
        self.save()

    @serialized_update
    def bind_subjects(self, subjects):
        self.data['subjects'] = deepcopy(subjects)
        self.save()

    def execution_subject_refs(self):
        """Refresh already observed dependencies without expanding goal scope."""
        return sorted({name for row in self.data['checks']
                       for name in row.get('observation',{}).get('execution_dependencies',{})})

    def applicability(self, goal):
        refs=requirement_closure(self.requirements,goal['requirement_refs'])
        return identity({'requirements':{r:self.requirements[r] for r in refs},
                         'checker':self.checkers[goal['checker']],
                         'checker_version':goal.get('checker_version'),
                         'condition':goal['acceptance'], 'subject_refs':goal['subject_refs']})

    @serialized_update
    def record(self, goal_id, result, *, executor_ref):
        if (result.project_id, result.run_id) != (self.project_id, self.run_id):
            raise ValueError('checker receipt belongs to another run')
        if self.execution_mode=='LEGACY':
            from veriarbor.governance import require_legacy
            require_legacy(project_id=self.project_id,run_id=self.run_id)
        if self.execution_mode=='IMPORTED_UNMANAGED':
            raise ValueError('IMPORTED_UNMANAGED_IS_AUDIT_ONLY')
        goals = {g['id']: g for g in self.data['plans'][-1]['goals']}
        g = goals[goal_id]
        binding = self.checkers[g['checker']]
        if executor_ref != binding or result.executor_ref != binding:
            raise ValueError('producer cannot attest a goal')
        if (result.project_id, result.run_id) != (self.project_id, self.run_id):
            raise ValueError('checker receipt belongs to another run')
        saved = self.store.load_result(self.project_id, self.run_id, result.node_id)
        if identity(saved.as_dict()) != identity(result.as_dict()):
            raise ValueError('checker receipt is not current stored execution')
        if self.execution_mode=='GOVERNED':
            authority=self.execution_authority
            if authority is None:
                raise ValueError('ACCEPTANCE_EXECUTION_AUTHORITY_REQUIRED: use the Host acceptance assembly')
            if result.succeeded:authority.validate_execution_result(result)
            else:authority.validate_failed_execution(result)
        observed = result.as_dict()['outputs'].get('goal_check', {})
        expected = {ref: self.data['subjects'].get(ref) for ref in g['subject_refs']}
        bindings_valid = (observed.get('execution') == 'VALID'
                 and observed.get('goal_id') == goal_id
                 and (g.get('checker_version') is None or observed.get('checker_version') == g['checker_version'])
                 and observed.get('condition_hash') == identity(g['acceptance'])
                 and observed.get('subjects') == expected and all(expected.values())
                 and bool(observed.get('evidence_refs')) and observed.get('observed') is not None
                 and observed.get('observed') not in ('', {}, []))
        valid = result.status.value == 'SUCCEEDED' and bindings_valid
        verdict = observed.get('verdict') if valid else 'INSUFFICIENT_EVIDENCE'
        provenance = {'status':'INSUFFICIENT_EVIDENCE','reason':'legacy evidence; no production provenance contract'}
        if (self.root/'provenance_contract.json').exists():
            from .provenance import ProvenanceGate
            provenance = ProvenanceGate(self.store,self.project_id,self.run_id).verify_check(result,g,expected)
            if provenance['status'] != 'TRUSTED':
                valid=False
                verdict='INSUFFICIENT_EVIDENCE'
            elif bindings_valid and provenance['chain']['verdict'] == 'FAILED':
                valid=True
                verdict='FAILED'
        if verdict not in {'VERIFIED', 'FAILED', 'HUMAN_DECISION_REQUIRED'}:
            verdict = 'INSUFFICIENT_EVIDENCE'
        row = {'goal_id': goal_id, 'verdict': verdict, 'subjects': observed.get('subjects'),
               'condition_hash': observed.get('condition_hash'), 'attempt_id': result.attempt_id,
               'node_id': result.node_id, 'run_id': result.run_id,
               'receipt_hash': identity(result.as_dict()), 'observation': observed,
               'applicability':self.applicability(g),
               'plan_revision': self.data['plans'][-1]['revision'], 'provenance':provenance}
        if valid and result.succeeded and self.execution_mode=='GOVERNED' and isinstance(
                observed.get('requirement_verdicts'), dict):
            row['requirement_verdicts'] = {
                ref: observed['requirement_verdicts'][ref] for ref in g['requirement_refs']
                if ref in observed['requirement_verdicts'] and 'objective' in self.requirements[ref]
            }
        if any(r['receipt_hash'] == row['receipt_hash'] and r['goal_id'] == goal_id for r in self.data['checks']):
            return next(r for r in self.data['checks'] if r['receipt_hash'] == row['receipt_hash'] and r['goal_id'] == goal_id)
        comparable = [r for r in self.data['checks'] if r['goal_id'] == goal_id
                      and r['subjects'] == row['subjects'] and r['condition_hash'] == row['condition_hash']]
        supersedes = list(observed.get('supersedes_receipts', []))
        if supersedes and not valid:
            raise ValueError('invalid observation cannot supersede evidence')
        if not set(supersedes) <= {r['receipt_hash'] for r in comparable}:
            raise ValueError('supersession must reference applicable evidence for the same goal')
        supersedes += [r['receipt_hash'] for r in comparable
                       if valid and r['node_id'] == row['node_id'] and r['attempt_id'] < row['attempt_id']]
        row['supersedes_receipts'] = sorted(set(supersedes))
        row['execution_mode'] = self.execution_mode.value
        row['node_commit_receipt_id'] = result.metadata.get('node_commit_receipt_id')
        row['node_failure_receipt_id'] = result.metadata.get('node_failure_receipt_id')
        self.data['checks'].append(row)
        self.save()
        return row

    def view(self, *, reload=True):
        if not (self.root/'provenance_contract.json').exists():
            return self._view(reload=reload)
        from .provenance import ProvenanceGate, ProvenanceError
        gate = ProvenanceGate(self.store, self.project_id, self.run_id)
        try:
            with gate.read_binding_snapshot():
                result = self._view(reload=reload, provenance_gate=gate)
            return result
        except ProvenanceError:
            # A changing/unavailable contract cannot yield trusted statistics.
            return self._view(reload=reload, provenance_gate=False)

    def _view(self, *, reload=True, provenance_gate=None, _historical_receipts=False):
        if reload:self._reload()
        eligible_checks=self.data['checks']
        if self.execution_mode=='GOVERNED':
            authority=self.execution_authority
            if authority is None:
                raise ValueError('ACCEPTANCE_EXECUTION_AUTHORITY_REQUIRED: use the Host acceptance assembly')
            eligible_checks=[]
            for historical in self.data['checks']:
                if historical.get('execution_mode')!='GOVERNED':continue
                try:
                    if _historical_receipts:
                        # Read-only metrics authenticate the exact immutable past
                        # attempt. Public view()/record() still require current epoch.
                        from cgkn.execution import BlockExecutionResult
                        self.store._validate_segment(historical['node_id'])
                        self.store._validate_segment(historical['attempt_id'])
                        path=self.root/'attempts'/historical['node_id']/(historical['attempt_id']+'.json')
                        saved=BlockExecutionResult.from_dict(json.loads(path.read_text(encoding='utf-8')))
                        receipt=authority._validate_historical_execution_result(saved)
                    else:
                        saved=self.store.load_result(self.project_id,self.run_id,historical['node_id'])
                        if not saved.succeeded:
                            fid=authority.validate_failed_execution(saved)
                            if fid==historical.get('node_failure_receipt_id') and identity(saved.as_dict())==historical['receipt_hash']:
                                eligible_checks.append(historical)
                            continue
                        receipt=authority.validate_execution_result(saved)
                    if (receipt.receipt_id==historical.get('node_commit_receipt_id')
                            and identity(saved.as_dict())==historical['receipt_hash']):
                        eligible_checks.append(historical)
                except (ValueError,KeyError,OSError):pass
        elif self.execution_mode=='IMPORTED_UNMANAGED':eligible_checks=[]
        plan = self.data['plans'][-1] if self.data['plans'] else {'goals': [], 'phases': []}
        from cgkn.adapters.veriarbor.substitution_adapter import replacements, reuse_cover
        replacement_proofs, replacement_checkers = replacements(self, provenance_gate)
        from .checker_revision import required_scoped_checker_versions
        required_versions = required_scoped_checker_versions(provenance_gate, plan['goals']) if provenance_gate else {}
        rows = []
        requirement_observations = {}
        for g in plan['goals']:
            from cgkn.execution.contracts import required_invocations
            declarations=getattr(self,'execution_contracts',lambda:[])()
            required=required_invocations(declarations,requirement_closure(self.requirements,g['requirement_refs']))
            current_checks=[]
            for row in eligible_checks:
                observed=row.get('observation',{})
                if required and (observed.get('execution_contract_identity')!=identity(required) or not observed.get('execution_dependencies')):continue
                if any(self.data['subjects'].get(name)!=digest for name,digest in observed.get('execution_dependencies',{}).items()):continue
                current_checks.append(row)
            checker_applicable = getattr(self, 'checker_applicable', None)
            applicable=[r for r in current_checks if r.get('applicability')==self.applicability(g)] if (
                checker_applicable is None or checker_applicable(g)) else []
            subjects = {ref: self.data['subjects'].get(ref) for ref in g['subject_refs']}
            native_available = any(r['goal_id'] == g['id'] and r['subjects'] == subjects
                                   and r['condition_hash'] == identity(g['acceptance'])
                                   for r in applicable)
            matching = []
            for historical in applicable:
                if historical['goal_id'] != g['id'] or historical['condition_hash'] != identity(g['acceptance']):
                    continue
                if historical['subjects'] == subjects:
                    matching.append(historical)
                    continue
                if native_available:
                    continue
                if any(self.requirements[ref].get('objective')=='process'
                       for ref in requirement_closure(self.requirements,g['requirement_refs'])):
                    # Output-equivalent substitution does not prove the behavior
                    # of a different method under the same process requirement.
                    continue
                peers = [r for r in applicable if r['goal_id'] == g['id']
                         and r['subjects'] == historical['subjects']
                         and r['condition_hash'] == historical['condition_hash']]
                superseded_peers = {h for r in peers for h in r.get('supersedes_receipts', ())}
                if historical['receipt_hash'] in superseded_peers or any(r['verdict'] != 'VERIFIED'
                        for r in peers if r['receipt_hash'] not in superseded_peers):
                    continue
                cover = reuse_cover(g, historical, subjects, replacement_proofs, replacement_checkers)
                if cover:
                    matching.append({**historical, 'certified_substitutions': cover,
                                     'effective_subjects': subjects})
            superseded = {h for r in matching for h in r.get('supersedes_receipts', [])}
            effective = [deepcopy(r) for r in matching if r['receipt_hash'] not in superseded]
            if provenance_gate is not None:
                from cgkn.execution import BlockExecutionResult
                gate=provenance_gate
                for row in effective:
                    try:
                        if gate is False:raise ValueError('untrusted binding snapshot')
                        path=self.root/'attempts'/row['node_id']/(row['attempt_id']+'.json')
                        raw=json.loads(path.read_text(encoding='utf-8'))
                        if identity(raw)!=row['receipt_hash']:raise ValueError('changed stored receipt')
                        verified=gate.verify_check(BlockExecutionResult.from_dict(raw),g,row['subjects'])
                        if verified['status']!='TRUSTED':row['verdict']='INSUFFICIENT_EVIDENCE'
                        else:row['verdict']=verified['chain']['verdict']
                        if reload:
                            from pathlib import Path
                            from .provenance import file_hash
                            for subject,path in gate.binding().get('current_artifacts',{}).items():
                                if subject in subjects and (not Path(path).is_file() or file_hash(path)!=subjects[subject]):
                                    row['verdict']='INSUFFICIENT_EVIDENCE'
                    except (OSError,ValueError,KeyError,TypeError):row['verdict']='INSUFFICIENT_EVIDENCE'
            required_version = required_versions.get(g['id']) or g.get('checker_version')
            if required_version:
                # A historical PASS remains authentic but does not cover a newer
                # checker version or newly required scoped observations. Retain
                # all counterexamples.
                effective = [r for r in effective if r['verdict'] != 'VERIFIED'
                             or r['observation'].get('checker_version') == required_version]
            # A counterexample is not outvoted by a later independent PASS.
            rank = {'FAILED': 0, 'HUMAN_DECISION_REQUIRED': 1, 'INSUFFICIENT_EVIDENCE': 2, 'VERIFIED': 3}
            record = min(effective, key=lambda r: (rank[r['verdict']], r['receipt_hash'])) if effective else None
            if provenance_gate is None:
                for ref in g['requirement_refs']:
                    if 'objective' not in self.requirements[ref]:
                        continue
                    facts = [(r['requirement_verdicts'][ref], r) for r in effective
                             if ref in r.get('requirement_verdicts', {})
                             and (not required_version or r['observation'].get('checker_version') == required_version
                                  or r['requirement_verdicts'][ref] == 'FAILED')
                             and r['requirement_verdicts'][ref] in rank]
                    if facts:
                        verdict, evidence = min(facts, key=lambda fact: (rank[fact[0]], fact[1]['receipt_hash']))
                        oracle = evidence['observation']['observed'].get('oracle', {})
                        details = oracle.get('observations')
                        detail = details.get(ref) if isinstance(details, dict) else None
                        detail = detail.get('observed') if isinstance(detail, dict) else None
                        reason = detail.get('reason') if isinstance(detail, dict) else None
                        requirement_observations.setdefault(ref, {})[g['id']] = {
                            'verdict': verdict, 'receipt_hash': evidence['receipt_hash'],
                            'node_id': evidence['node_id'], 'attempt_id': evidence['attempt_id'],
                            **({'reason': reason[:500]} if isinstance(reason, str) else {}),
                        }
            rows.append({**g, 'verdict': record['verdict'] if record else 'INSUFFICIENT_EVIDENCE',
                         'evidence': ({k:v for k,v in record.items() if k not in {'observation','applicability'}} | {'evidence_refs':record['observation'].get('evidence_refs',[]),'reason':record['observation']['observed'].get('reason') if isinstance(record['observation'].get('observed'),dict) else None}) if record else None, 'must': any(self.requirements[r]['must'] for r in g['requirement_refs'])})
        uncovered = [r for r, req in self.requirements.items() if req['must'] and not req.get('children') and
                     not any(r in g['requirement_refs'] for g in rows)]
        phases = []
        for p in plan['phases']:
            required = [g for g in rows if g['phase_id'] == p['id'] and g['must']]
            phase_status = 'NOT_REQUIRED' if not required else 'VERIFIED' if all(g['verdict']=='VERIFIED' for g in required) else 'FAILED' if any(g['verdict']=='FAILED' for g in required) else 'INSUFFICIENT_EVIDENCE'
            phases.append({**p, 'acceptance': phase_status})
        for _ in phases:
            for p in phases:
                if any(next(x for x in phases if x['id']==dep)['acceptance'] not in {'VERIFIED','NOT_REQUIRED'} for dep in p.get('depends_on', [])):
                    if p['acceptance'] != 'FAILED': p['acceptance']='INSUFFICIENT_EVIDENCE'
        from cgkn.adapters.veriarbor.acceptance_adapter import obligation_rollup
        reduction = obligation_rollup(self.requirements, rows, requirement_observations)
        obligations = reduction['obligations']
        completion = reduction['completion']
        coverage = reduction['evidence_coverage']
        hard_verdict = reduction['hard_verdict']
        total = sum(r['weight'] for r in obligations.values())
        complete = bool(rows) and not uncovered and hard_verdict == 'VERIFIED' and total > 0 and all(p['acceptance'] in {'VERIFIED','NOT_REQUIRED'} for p in phases)
        return {**({'required_checker_versions': required_versions} if required_versions else {}),
                **({'requirement_observations': requirement_observations} if requirement_observations else {}),
                'obligations':obligations, 'hard_verdict':hard_verdict, 'completion':completion, 'evidence_coverage':coverage,
                'requirements': self.requirements, 'checker_bindings':self.checkers, 'subject_identities':self.data['subjects'], 'goals': rows, 'phases': phases,
                'uncovered_must': uncovered, 'complete': complete,
                'evidence_mode':'production_provenance' if (self.root/'provenance_contract.json').exists() else 'legacy_unverified_provenance',
                'progress_basis': 'verified required goals; not executed tasks or elapsed time'}

    def progress_snapshot(self, gaps=(), contracts=None):
        """Current authenticated Goal/Utility observations for the existing Agent.

        Ignore declared current values and producer progress metadata. Missing or
        ambiguous outcome receipts stay UNKNOWN; this projection grants no PASS.
        """
        from dataclasses import asdict, replace
        from veriarbor.capability import GoalGap, CapabilityContract, validate_evidence
        view = self.view()
        goals = {g['id']:g for g in view.get('goals', []) if g['must']} if (
            self.execution_mode=='GOVERNED' and self.execution_authority) else {}
        classified = {requirement_gap_id(self.project_id, ref, self.requirements[ref], goal['id']): ref
                      for goal in goals.values() for ref in goal['requirement_refs']
                      if 'objective' in self.requirements[ref]}
        result = {'acceptance':sorted(k for k,g in goals.items() if g['verdict']=='VERIFIED'),
                  'failed':sorted(k for k,g in goals.items() if g['verdict']=='FAILED'), 'gaps':{}}
        contracts = contracts or {}
        from cgkn.state.capability_ledger import load
        nodes = load(self.store,self.project_id,self.run_id)['nodes']
        authority = self.execution_authority
        for raw in gaps:
            gap = GoalGap(**raw); values = []
            goal = goals.get(gap.goal_id)
            if goal and goal.get('evidence'):
                if gap.metric_id=='verified_acceptance_evidence' and (gap.target,gap.comparison)==(1,'>='):
                    ref = classified.get(gap.gap_id)
                    verdict = view['obligations'][ref]['verdict'] if ref else goal['verdict']
                    if verdict in {'VERIFIED','FAILED'}:values.append(int(verdict=='VERIFIED'))
            if self.execution_mode=='GOVERNED' and authority and goal:
                for node_id,row in nodes.items():
                    cap = row.get('capability_id')
                    if cap not in gap.capability_ids or cap not in contracts:continue
                    contract = CapabilityContract(**contracts[cap])
                    if contract.parent_goal!=gap.goal_id:continue
                    metric = next((m for m in contract.acceptance_metrics if m.metric_id==gap.metric_id
                        and m.stage=='UTILITY_VERIFIED' and (m.target,m.comparison)==(gap.target,gap.comparison)),None)
                    if metric is None:continue
                    try:
                        receipt = authority.validate_receipt(row.get('commit_receipt_id'),
                            node_id=node_id, capability_id=cap, contract_hash=contract.fingerprint)
                        from cgkn.artifacts.hash import file_hash
                        if any(file_hash(path)!=sha for path,sha in receipt.input_hashes.items()):continue
                        permit = authority.permit(receipt.permit_id)
                        for path,rid in permit.input_bindings.get('producer_receipts',{}).items():
                            authority.validate_receipt(rid,output_path=path,output_hash=receipt.input_hashes[path])
                        outcomes = [e['data'] for e in authority.events()
                            if e['event_type']=='NODE_OUTCOME_EVALUATED' and e['data'].get('receipt_id')==receipt.receipt_id]
                        if any(authority.registry.identity(o['checker_identity']['checker_id']).as_dict()!=o['checker_identity']
                               for o in outcomes):continue
                        if sum(gap.metric_id in o['observations'] for o in outcomes)!=1:continue
                        outcome_ids = [o['outcome_id'] for o in outcomes]
                        obs,objects,checkers,scopes = authority.acceptance_observations(receipt.receipt_id,outcome_ids)
                        item,binding = obs.get(gap.metric_id),scopes.get(gap.metric_id)
                        if (item and binding and binding[0].allows('UTILITY_VERIFIED',binding[1])
                                and item.evidence.current(objects,checkers)
                                and validate_evidence(item.evidence,consumer='UTILITY_VERIFIED',
                                    required_scope={'PROJECT':self.project_id,'CAPABILITY':cap},
                                    required_context={'contract_hash':contract.fingerprint})=='VALID'
                                and metric.compare(item.actual)!='UNKNOWN'):
                            values.append(item.actual)
                    except (ValueError,KeyError,OSError,RuntimeError):
                        continue
            current = values[0] if values and all(v==values[0] for v in values) else None
            result['gaps'][gap.gap_id] = asdict(replace(gap,current=current,
                status='OPEN' if current is None and gap.status=='CLOSED' else gap.status,
                evidence_confidence=1 if current is not None else 0))
        return result

    def revalidation_scope(self, dag, *, changed_nodes=(), changed_checkers=()):
        """Project dependency impact onto goals; do not schedule or mutate evidence."""
        from cgkn.adapters.veriarbor.block_adapter import local_scope
        affected, bubbles = local_scope(dag, changed_nodes)
        affected = set(affected)
        goals = self.data['plans'][-1]['goals'] if self.data['plans'] else []
        return {'affected_tasks': sorted(affected),
                'recheck_goals': sorted(g['id'] for g in goals if
                    affected.intersection(g.get('task_refs', [])) or g['checker'] in changed_checkers),
                'authority': 'one-hop impact inspection only; no automatic execution or certificate reuse',
                'boundary_recheck_required': sorted(changed_nodes)}

    def render(self):
        """Escaped, read-only report from the same records; no invented dates."""
        import html
        view = self.view()
        esc = lambda value: html.escape(str(value))
        rows = ''.join('<tr>' + ''.join('<td>'+esc(value)+'</td>' for value in
            (g['phase_id'], g['id'], g['acceptance'], g['verdict'],
             'inspect evidence gap' if g['verdict']!='VERIFIED' else 'verified properties only',
             g['evidence']['node_id'] if g['evidence'] else 'not checked')) + '</tr>' for g in view['goals'])
        page = '<!doctype html><meta charset="utf-8"><title>Goal acceptance</title><h1>Goal acceptance</h1>'
        page += '<p>Relative milestones; no reliable calendar estimate supplied. Execution completion is not acceptance.</p>'
        page += '<p>Uncovered MUST: '+esc(view['uncovered_must'])+'</p>'
        page += '<table border="1"><tr><th>Phase</th><th>Goal</th><th>Condition</th><th>Acceptance</th><th>Next</th><th>Receipt node</th></tr>'+rows+'</table>'
        page += '<pre>'+esc(json.dumps(view['phases'], ensure_ascii=False, indent=2))+'</pre>'
        path = self.root / 'stage-view.html'
        path.write_text(page, encoding='utf-8')
        return path
