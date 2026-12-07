"""Derived task feedback in FileRunStore, never an acceptance authority.

Terminal facts are immutable and immediately visible. Semantic evaluations are
versioned hypotheses; only existing goal acceptance can establish delivery.
"""
from __future__ import annotations

import hashlib
import json
import re
from collections.abc import Mapping
from pathlib import Path, PurePosixPath

from cgkn.component.spec import _thaw
from cgkn.artifacts.evidence_identity import digest




class TaskFeedback:
    def __init__(self, store, project_id, run_id, *, authority=None):
        self.store = store
        self.project_id, self.run_id = project_id, run_id
        self.root = store.run_dir(project_id, run_id)
        if authority is not None and (authority.project_id, authority.run_id) != (project_id, run_id):
            raise ValueError('feedback execution authority scope mismatch')
        self.authority = authority

    @staticmethod
    def objective_gaps(acceptance, priorities):
        """Project current checker facts into feedback without inferring a cause."""
        gaps = []
        observations = acceptance.get('requirement_observations', {})
        for ref, obligation in acceptance['obligations'].items():
            if obligation['verdict'] == 'VERIFIED':
                continue
            requirement = acceptance['requirements'][ref]
            gap = {'requirement_ref': ref, 'verdict': obligation['verdict'],
                   'must': obligation['must'], 'priority': priorities[ref]}
            if 'objective' in requirement:
                gap['objective'] = requirement['objective']
                gap['observations'] = list(observations.get(ref, {}).values())
                gap['cause_status'] = 'UNKNOWN; checker observations describe the tested scope'
            gaps.append(gap)
        return sorted(gaps, key=lambda gap: (-gap['priority'], gap['requirement_ref']))

    def terminal(self, result, node):
        """Called by the coordinator only after the immutable receipt commits."""
        receipt = self.root / 'attempts' / result.node_id / (result.attempt_id + '.json')
        raw = json.loads(receipt.read_text(encoding='utf-8'))
        if raw != result.as_dict():
            raise ValueError('feedback receipt mismatch')
        ref = receipt.relative_to(self.root).as_posix()
        identity = digest([self.project_id, self.run_id, result.node_id, result.attempt_id])
        path = self.root / 'feedback' / (identity + '.json')
        row = dict(identity=identity, node_id=result.node_id, attempt_id=result.attempt_id,
            parent_id=node.parent_id, goal=str(node.config.get('leaf_contract',{}).get('leaf_goal',node.config.get('goal', result.node_id))),
            receipt_ref=ref, receipt_sha256=digest(raw), status=result.status.value,
            error=raw.get('error'), capability_ref=node.capability_ref,
            actual_model=raw.get('usage', {}).get('model') or 'UNKNOWN',
            routing=raw.get('usage', {}).get('routing', {}),
            evaluation_state='NOT_REQUIRED_META' if node.config.get('meta_operation') or raw.get('metadata',{}).get('reconciliation') or result.executor_ref == 'task.evaluate@1' else 'PENDING',
            business_acceptance='INSUFFICIENT_EVIDENCE')
        row.update(task_class=str(node.config.get('task_class',node.capability_ref)),
            operation=str(node.config.get('operation',node.capability_ref)),
            config_hash=str(raw.get('usage',{}).get('config_hash','UNKNOWN')),
            repair_count=int(node.config.get('repair_count',0)),role=str(node.config.get('role','worker')))
        refs=raw.get('metadata',{}).get('typed_observation_refs',[])
        row['deliverable_verdict'] = raw.get('metadata',{}).get('deliverable_verdict','LEGACY_UNQUALIFIED_DELIVERABLE')
        row['implementation_progress'] = raw.get('metadata',{}).get('implementation_progress')
        row['capability_scope'] = {k:_thaw(node.config.get(k,'UNKNOWN')) for k in ('artifact_domain','environment','tool_identity')}
        if refs:
            from cgkn.execution.observations import Observations
            observations=Observations(self.store,self.project_id,self.run_id)
            for ref in refs:observations.resolve(ref)
            row['typed_observation_refs']=refs
        if path.exists():
            if json.loads(path.read_text(encoding='utf-8')) != row:
                raise ValueError('conflicting terminal feedback')
        else:
            self.store.immutable_json(path, row)
        return row

    def revise(self, identity, revision, evaluation, *, supersedes=None):
        """Trusted evaluator output is advisory, including when it says success.

        Explicit predecessor revisions prevent arrival order from deciding truth.
        Replayed identical revisions are idempotent; conflicts are rejected.
        """
        self.store.require_current_project_run(self.project_id,self.run_id)
        self.store._validate_segment(identity)
        facts = json.loads((self.root / 'feedback' / (identity + '.json')).read_text(encoding='utf-8'))
        self._identify_fact(identity, facts)
        self._verify_receipt(facts)
        if facts['evaluation_state'] == 'NOT_REQUIRED_META':
            raise ValueError('meta operations must not recursively evaluate themselves')
        if not isinstance(revision, int) or isinstance(revision, bool) or revision < 1:
            raise ValueError('positive evaluation revision required')
        if supersedes != (revision - 1 if revision > 1 else None):
            raise ValueError('explicit contiguous predecessor required')
        directory = self.root / 'evaluations' / identity
        if revision > 1 and not (directory / f'{supersedes:06d}.json').exists():
            raise ValueError('evaluation predecessor missing')
        allowed = {'observations', 'evidence_refs', 'hypothesis', 'uncertainty',
                   'required_capabilities', 'candidate_lesson', 'recommendation', 'model'}
        v2 = {'evaluation_id','source_attempt_id','capability_tags','outcome_interpretation',
              'failure_domain','failure_reason_summary','confidence','informative_for_routing',
              'why_this_recommendation','unresolved_questions'}
        if set(evaluation)-{'supporting_feedback'} not in (allowed, allowed | v2) or not isinstance(evaluation['evidence_refs'], list):
            raise ValueError('invalid advisory evaluation contract')
        if not evaluation['evidence_refs'] or any(r != facts['receipt_ref'] for r in evaluation['evidence_refs']):
            raise ValueError('evaluation must cite the exact public attempt receipt')
        self._verify_support(facts, evaluation)
        row = dict(identity=identity, revision=revision, supersedes=supersedes,
                   receipt_sha256=facts['receipt_sha256'], advisory=evaluation,
                   acceptance_authority=False)
        from cgkn.protocol.review_policy import review_kind
        row['review_kind'] = review_kind(facts.get('actual_model'), evaluation.get('model'))
        row['producer_actual_model'] = facts.get('actual_model', 'UNKNOWN')
        row['reviewer_actual_model'] = evaluation.get('model', 'UNKNOWN')
        path = directory / f'{revision:06d}.json'
        if path.exists():
            if json.loads(path.read_text(encoding='utf-8')) != row:
                raise ValueError('conflicting evaluation revision')
        else:
            self.store.immutable_json(path, row)
        return row

    def resolve_link(self, pointer, *, allow_pending=False, authenticate=False):
        source = self._linked_source(pointer)
        if allow_pending and not (source.root / 'feedback' / (pointer['identity'] + '.json')).exists():
            return None
        row = source.attempt(pointer['identity'])
        if authenticate:
            source._authenticate_observation(row)
        return row

    def linked_context(self, materials, declarations, *, diagnostics=None, strict_required=False, navigation=False):
        """Project exact feedback from materials selected by ContextPacker."""
        links = {row['path']: row for row in declarations if row.get('feedback_link') is True
                 and row.get('sha256') and row.get('mode', 'full') == 'full'}
        observations = []
        for material in materials:
            link = links.get(material['path'])
            if link is None:
                continue
            try:
                pointer = json.loads(material['content'])
                source = self.resolve_link(pointer, allow_pending=True, authenticate=True)
                if source is None:
                    continue
                observation = self.observation(source, run_id=pointer['run_id'], navigation=navigation)
            except (ValueError, OSError, KeyError) as exc:
                if diagnostics is None or (strict_required and link.get('required')):
                    raise
                diagnostics.append({'path': link['path'], 'reason': str(exc)})
                continue
            observation['link'] = {key: link[key] for key in ('path', 'task_refs', 'requirement_refs') if key in link}
            observations.append(observation)
        return observations

    def observation(self, row, *, run_id=None, navigation=False):
        origin = self.store.run_dir(self.project_id, row.get('origin_run_id', run_id or self.run_id))
        observation = {key: row[key] for key in ('node_id', 'attempt_id', 'capability_ref', 'receipt_sha256')}
        observation['receipt_ref'] = (origin / row['receipt_ref']).relative_to(self.store.root).as_posix()
        if navigation:
            observation['receipt_file_ref'] = self.store.evidence_reference(origin / row['receipt_ref'])
        if 'status' in row:
            observation['status'] = row['status']
        evaluation = row['evaluation']
        if evaluation:
            revision = evaluation['revision']
            advisory = evaluation['advisory']
            observation['advisory'] = {
                'revision': revision,
                'ref': self.store.evidence_reference(origin / 'evaluations' / row['identity'] / f'{revision:06d}.json'),
                'acceptance_authority': False,
                **({'supporting_feedback': advisory['supporting_feedback']} if 'supporting_feedback' in advisory else {}),
                **{key + '_excerpt': advisory[key][:256] for key in ('candidate_lesson', 'uncertainty', 'recommendation')
                   if isinstance(advisory.get(key), str)},
            }
        return observation

    def _linked_source(self, pointer):
        if (not isinstance(pointer, dict) or set(pointer) != {'kind', 'run_id', 'identity'}
                or pointer['kind'] != 'VeriArborTaskFeedbackLink'
                or not isinstance(pointer['identity'], str) or not re.fullmatch('[a-f0-9]{64}', pointer['identity'])
                or not isinstance(pointer['run_id'], str)):
            raise ValueError('invalid project feedback link')
        if pointer['run_id'] not in self.store.execution_lineage(self.project_id, self.run_id):
            raise ValueError('feedback link outside the current project execution lineage')
        return self._source(pointer['run_id'])

    def _source(self, run_id):
        authority = self.authority
        if authority is not None and run_id != self.run_id:
            authority = authority.historical_authority(run_id)
        return TaskFeedback(self.store, self.project_id, run_id, authority=authority)

    def _verify_support(self, fact, evaluation):
        support = evaluation.get('supporting_feedback', [])
        if not isinstance(support, list) or len(support) > 8:
            raise ValueError('supporting feedback must be a bounded list')
        if not support:
            return
        self._authenticate_observation(fact)
        lineage = self.store.execution_lineage(self.project_id, self.run_id)
        seen = {(self.run_id, fact['identity'])}
        for ref in support:
            if (not isinstance(ref, dict) or set(ref) != {'run_id', 'identity', 'receipt_sha256', 'relation'}
                    or any(not isinstance(value, str) for value in ref.values())
                    or ref['relation'] not in {'supports', 'limits', 'contradicts', 'supplements'}
                    or not re.fullmatch('[a-f0-9]{64}', ref['identity'])):
                raise ValueError('invalid supporting feedback reference')
            key = (ref['run_id'], ref['identity'])
            if key[0] not in lineage or key in seen:
                raise ValueError('duplicate or out-of-lineage supporting feedback')
            seen.add(key)
            source = self._source(key[0])
            related = source._fact(key[1])
            if related['receipt_sha256'] != ref['receipt_sha256']:
                raise ValueError('supporting feedback receipt hash mismatch')
            source._authenticate_observation(related)

    def _authenticate_observation(self, fact):
        from cgkn.execution import BlockExecutionResult

        raw = self._verify_receipt(fact)
        result = BlockExecutionResult.from_dict(raw)
        if (result.project_id, result.run_id, result.node_id, result.attempt_id) != (
                self.project_id, self.run_id, fact['node_id'], fact['attempt_id']):
            raise ValueError('feedback attempt identity mismatch')
        authority = self.authority
        if authority is None:
            raise ValueError('feedback verification requires execution authority')
        if result.succeeded:
            authority._validate_historical_execution_result(result)
        else:
            authority.validate_failed_execution(result, require_current_epoch=False)

    def attempt(self, identity):
        """Resolve an exact attempt; bounded context is only a navigation view."""
        fact = self._fact(identity)
        return {**fact, 'evaluation': self._evaluation(fact)}

    def _fact(self, identity):
        self.store._validate_segment(identity)
        fact = json.loads((self.root / 'feedback' / (identity + '.json')).read_text(encoding='utf-8'))
        self._identify_fact(identity, fact)
        self._verify_receipt(fact)
        return fact

    def _identify_fact(self, identity, fact):
        self.store._validate_segment(fact['node_id'])
        self.store._validate_segment(fact['attempt_id'])
        expected_ref = f"attempts/{fact['node_id']}/{fact['attempt_id']}.json"
        if fact['identity'] != identity or identity != digest([
                self.project_id, self.run_id, fact['node_id'], fact['attempt_id']]):
            raise ValueError('feedback identity mismatch')
        if fact['receipt_ref'] != expected_ref:
            raise ValueError('feedback receipt reference mismatch')

    def _verify_receipt(self, fact):
        receipt = json.loads((self.root / fact['receipt_ref']).read_text(encoding='utf-8'))
        if digest(receipt) != fact['receipt_sha256']:
            raise ValueError('feedback receipt hash mismatch')
        return receipt

    def _evaluation(self, fact):
        identity = fact['identity']
        revisions = sorted((self.root / 'evaluations' / identity).glob('*.json'))
        evaluation = None
        if revisions:
            path = revisions[-1]
            evaluation = json.loads(path.read_text(encoding='utf-8'))
            refs = evaluation.get('advisory', {}).get('evidence_refs')
            if (evaluation.get('identity') != identity
                    or evaluation.get('revision') != int(path.stem)
                    or evaluation.get('receipt_sha256') != fact['receipt_sha256']
                    or evaluation.get('acceptance_authority') is not False
                    or not isinstance(refs, list) or not refs
                    or any(ref != fact['receipt_ref'] for ref in refs)):
                raise ValueError('advisory evaluation receipt binding mismatch')
            self._verify_support(fact, evaluation['advisory'])
        return evaluation

    def context(self, *, node_ids=None, limit=8, navigation=False):
        """Select from retained facts before verifying the receipts actually projected."""
        rows = []
        for path in sorted((self.root / 'feedback').glob('*.json')):
            fact = json.loads(path.read_text(encoding='utf-8'))
            if node_ids is not None and fact['node_id'] not in node_ids:
                continue
            self._identify_fact(path.stem, fact)
            rows.append(fact)
        # Highest attempt per logical node is current; old failures remain on disk.
        latest = {}
        for row in rows:
            if row['attempt_id'] > latest.get(row['node_id'], {}).get('attempt_id', ''):
                latest[row['node_id']] = row
        origins = {}
        authority = self.authority
        inherited = ((self.store.succession(self.project_id, self.run_id) or {}).get('results', {})
                     if authority else {})
        if inherited:
            tree = (authority.committed_tree() or {}).get('tree', {})
            current_nodes = {node['id']: node for node in tree.get('nodes', [])}
        for node, reference in inherited.items():
            if (node in latest or (node_ids is not None and node not in node_ids)
                    or current_nodes.get(node) != reference['node']):
                continue
            run_id = reference['run_id']
            relative = PurePosixPath(reference['attempt']['path'])
            if (run_id == self.run_id or relative.suffix != '.json'
                    or relative.parts[:-1] != (self.project_id, run_id, 'attempts', node)):
                raise ValueError('inherited feedback receipt reference mismatch')
            owner = self._source(run_id)
            identity = digest([self.project_id, run_id, node, relative.stem])
            path = owner.root / 'feedback' / (identity + '.json')
            if path.is_file():
                fact = json.loads(path.read_text(encoding='utf-8'))
                owner._identify_fact(identity, fact)
                latest[node] = {**fact, 'origin_run_id': run_id}
                origins[identity] = owner
        selected = sorted(latest.values(), key=lambda r: (r['status'] == 'SUCCEEDED', r['node_id']))
        earlier_evaluated = {}
        stagnant = {}
        for row in rows:
            node = row['node_id']
            if (limit and row['attempt_id'] != latest[node]['attempt_id']
                    and row['attempt_id'] > earlier_evaluated.get(node, {}).get('attempt_id', '')):
                evaluation = self._evaluation(row)
                if evaluation and evaluation['advisory'].get('candidate_lesson'):
                    earlier_evaluated[node] = {**row, 'evaluation': evaluation}
            progress = row.get('implementation_progress') or {}
            if progress.get('verdict') == 'NO_IMPLEMENTATION_PROGRESS':
                # A new observation can justify another attempt. A new receipt
                # ID alone is not new evidence; compare normalized observations.
                key = (row['node_id'], progress.get('strategy_hash'), progress.get('observation_hash'))
                if key[1] and key[2]:
                    stagnant.setdefault(key, []).append(row)
        verified = set()

        def verify(row):
            if row['identity'] not in verified:
                owner = origins.get(row['identity'], self)
                owner._verify_receipt(row)
                if owner is not self:
                    outcome = self.store.load_result(self.project_id, self.run_id, row['node_id'])
                    if (outcome.run_id != owner.run_id or outcome.attempt_id != row['attempt_id']
                            or digest(outcome.as_dict()) != row['receipt_sha256']):
                        raise ValueError('inherited feedback attempt changed')
                    if outcome.succeeded:
                        authority.validate_execution_result(outcome)
                    else:
                        authority.validate_failed_execution(outcome)
                verified.add(row['identity'])

        def evaluated(row):
            owner = origins.get(row['identity'], self)
            value = {**row, 'evaluation': owner._evaluation(row)}
            return navigation_row(value, owner)

        def navigation_row(row, owner):
            if not navigation:
                return row
            observation = owner.observation(row, navigation=True)
            result = {key: value for key, value in row.items() if key != 'evaluation'}
            result.update(observation)
            progress = row.get('implementation_progress')
            if isinstance(progress, dict):
                result['implementation_progress'] = {key: progress[key] for key in (
                    'verdict', 'observation_hash', 'strategy_hash', 'regressions', 'suggested_actions', 'evidence_refs')
                    if key in progress}
            return result

        items = []
        for row in selected[:limit]:
            verify(row)
            items.append(evaluated(row))
        earlier = sorted(earlier_evaluated.items())[:limit]
        for _, row in earlier:
            verify(row)
        experience_keys = ('identity', 'node_id', 'attempt_id', 'capability_ref', 'receipt_ref', 'receipt_sha256',
                           'receipt_file_ref')
        advisory_experience = [{key: item[key] for key in (*experience_keys, 'evaluation', 'advisory') if key in item}
                               for _, row in earlier for item in (navigation_row(row, self),)]
        progress_signals = []
        for key, repeated in stagnant.items():
            if len(repeated) < 2:
                continue
            for row in repeated:
                verify(row)
            progress_signals.append({'signal':'REPEATED_NO_PROGRESS_STRATEGY', 'node_id':key[0],
                'strategy_hash':key[1], 'observation_hash':key[2],
                'evidence_refs':[row['receipt_ref'] for row in repeated],
                'suggested_actions':['inspect','split','change_route','different_strategy']})
        return {'items': items, 'total_nodes': len(latest),
                'advisory_experience': advisory_experience,
                'progress_signals':progress_signals,
                'business_successes': 0, 'statistics_scope': 'execution observations; acceptance not inferred'}

    def localized(self, tree, node_id, *, limit=8):
        """Navigation over ownership and dependency closure; no sibling broadcast."""
        from cgkn.orchestration.invalidation import relationship_closure

        nodes = tree.by_id
        if node_id not in nodes:
            raise ValueError('unknown feedback target')
        upstream = {key: (*node.depends_on, *((node.parent_id,) if node.parent_id else ()))
                    for key, node in nodes.items()}
        relevant = relationship_closure({node_id}, upstream)
        # A structural owner sees descendant summaries, never their private raw data.
        if not nodes[node_id].executable:
            children = {}
            for node in nodes.values():
                children.setdefault(node.parent_id, set()).add(node.id)
            relevant.update(relationship_closure({node_id}, children))
        result = self.context(node_ids=relevant, limit=limit)
        result['closure'] = sorted(relevant)
        result['authority'] = 'raw receipt references; runtime navigation only'
        return result

    def statistics(self, acceptance=None):
        """Rebuild current contributions; never turn advisory confidence into wins.

        A trusted goal checker may explicitly cite affected task receipt hashes
        in goal_check.task_receipts. Older unlinked checks remain unassessed.
        """
        current = self.context(limit=100000)['items']
        goals = acceptance.view()['goals'] if acceptance else []
        contributions = []
        for fact in current:
            checks = []
            for goal in goals:
                evidence = goal.get('evidence') or {}
                matching = [row for row in acceptance.data['checks']
                            if row.get('receipt_hash') == evidence.get('receipt_hash')]
                if matching and fact['receipt_sha256'] in matching[-1]['observation'].get('task_receipts', []):
                    checks.append({'goal_id': goal['id'], 'verdict': goal['verdict'],
                                   'receipt_hash': evidence['receipt_hash']})
            verdict = ('FAILED' if any(c['verdict'] == 'FAILED' for c in checks)
                       else 'VERIFIED' if checks and all(c['verdict'] == 'VERIFIED' for c in checks)
                       else 'INSUFFICIENT_EVIDENCE')
            contributions.append({'node_id': fact['node_id'], 'attempt_id': fact['attempt_id'],
                'actual_model': fact.get('actual_model', 'UNKNOWN'), 'capability_ref': fact['capability_ref'],
                'execution': fact['status'], 'acceptance': verdict, 'evidence': checks,
                'confirmed_model_success': verdict == 'VERIFIED' and fact['status'] == 'SUCCEEDED' and fact.get('actual_model', 'UNKNOWN') != 'UNKNOWN' and fact.get('routing', {}).get('identity_status') == 'MATCH',
                'evaluation_revision': (fact['evaluation'] or {}).get('revision')})
        return {'snapshot_sha256': digest(contributions), 'contributions': contributions,
                'scope': 'linked checked properties only; not a model ranking or whole-project delivery'}

    def publish_candidate(self, identity, revision):
        """Publish an advisory candidate via the existing knowledge schema.

        It remains excluded from approved retrieval until the existing review
        process validates it. No automatic acceptance from a model score.
        """
        from cgnk_knowledge.store import new_project_knowledge_pack, upsert_knowledge_items
        self.store._validate_segment(identity)
        row = json.loads((self.root / 'evaluations' / identity / f'{revision:06d}.json').read_text(encoding='utf-8'))
        source = f'evaluations/{identity}/{revision:06d}.json'
        item = {'kind': 'KnowledgeItem', 'id': 'evaluation-' + identity + '-' + str(revision),
            'title': 'Task evaluation candidate', 'type': 'research_finding',
            'scope': 'project', 'content': row['advisory']['candidate_lesson'],
            'source_refs': [source], 'tags': row['advisory']['required_capabilities'],
            'importance': 'medium', 'need_state': 'needed_later', 'retention': 'keep',
            'review_state': 'candidate', 'status': 'uncertain', 'visibility': 'public',
            'supersedes': [], 'stable_hash': digest(row), 'diagnostics': []}
        pack = upsert_knowledge_items(new_project_knowledge_pack(self.project_id), [item])
        path = self.root / 'knowledge_candidates' / (item['id'] + '.json')
        if path.exists() and json.loads(path.read_text(encoding='utf-8')) != pack:
            raise ValueError('candidate publication identity conflict')
        self.store.immutable_json(path, pack)
        return {'path': path.relative_to(self.root).as_posix(), 'sha256': digest(pack),
                'review_state': 'candidate', 'publication': 'not approved reusable experience'}


    def recorded_context(self, node_ids=None):
        """Read retained conclusions as historical notes, without qualifying attempts."""
        from json import loads

        latest = {}
        advice = {}
        for path in sorted((self.root / 'feedback').glob('*.json')):
            fact = loads(path.read_text(encoding='utf-8'))
            node = fact['node_id']
            if node_ids is not None and node not in node_ids:
                continue
            self._identify_fact(path.stem, fact)
            row = {key: fact[key] for key in ('attempt_id', 'status', 'error', 'capability_ref', 'receipt_ref')}
            if row['attempt_id'] > latest.get(node, {}).get('attempt_id', ''):
                latest[node] = row
            evaluations = self.root / 'evaluations' / fact['identity']
            entries = sorted(evaluations.glob('*.json'))
            if entries and row['attempt_id'] > advice.get(node, {}).get('attempt_id', ''):
                item = loads(entries[-1].read_text(encoding='utf-8'))
                if item['identity'] != fact['identity'] or item['receipt_sha256'] != fact['receipt_sha256']:
                    raise ValueError('historical feedback identity mismatch')
                advisory = item['advisory']
                advice[node] = {'attempt_id': row['attempt_id'], 'ref': self.store.evidence_reference(entries[-1]),
                                **{key: advisory[key] for key in ('candidate_lesson', 'recommendation', 'uncertainty')
                                   if key in advisory}}
        return {node: {**row, **({'advisory': advice[node]} if node in advice else {})}
                for node, row in latest.items()}


class FrozenKnowledge:
    """Adapter to the existing ProjectKnowledgePack retrieval contract.

    The caller supplies an explicitly public, finalized snapshot. This adapter
    never scans the Corpus, private files, or live candidate knowledge.
    """
    def __init__(self, pack):
        if pack.get('kind') != 'ProjectKnowledgePack':
            raise ValueError('existing ProjectKnowledgePack required')
        self.pack = json.loads(json.dumps(pack))
        self.version = digest(self.pack)

    def retrieve(self, tags):
        from cgnk_knowledge.retrieve import retrieve_relevant_knowledge
        # Existing retrieval ranks broad candidates. Narrow visibility here to
        # approved, current, relevant facts before invoking that same retriever.
        public = {**self.pack, 'all_items': [item for item in self.pack.get('all_items', [])
            if item.get('review_state') == 'accepted' and item.get('status') == 'active'
            and item.get('visibility') == 'public'
            and set(item.get('tags', [])) & set(tags)]}
        result = retrieve_relevant_knowledge(public, {'selected_modules': list(tags), 'max_items': 4})
        value = {'snapshot_sha256': self.version, 'selected_items': result['selected_items'],
                 'applied_lesson_ids': [i['id'] for i in result['selected_items']],
                 'scope': 'finalized public knowledge only'}
        return {**value, 'context_sha256': digest(value)}
