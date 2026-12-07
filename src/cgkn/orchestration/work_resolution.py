"""Factual work resolution over declared contracts and implementation facts.

This module neither executes work nor chooses a project strategy. A composition,
variant or replacement must be explicitly proposed by the Agent.
"""
from copy import deepcopy
from veriarbor.capability import CapabilityContract


WORK_STATES = frozenset({'PLANNED', 'RESOLVED', 'READY', 'EXECUTING', 'WAITING_WORKER',
                         'VERIFYING', 'DONE', 'REJECTED', 'SUPERSEDED', 'BLOCKED'})


def work_item(value):
    required = {'work_item_id', 'outcome', 'capability_ref', 'required_contract',
                'input_ports', 'output_ports', 'effects', 'mutation_scope', 'source_refs',
                'acceptance_goals', 'budget', 'blocking'}
    if not isinstance(value, dict) or not required <= set(value) or set(value)-required-{
            'composition', 'variant_ref', 'replace_node', 'experiment_id', 'research'}:
        raise ValueError('WORK_ITEM_SCHEMA_INVALID')
    if any(not isinstance(value[k], str) or not value[k].strip()
           for k in ('work_item_id', 'outcome', 'capability_ref', 'required_contract')):
        raise ValueError('WORK_ITEM_IDENTITY_REQUIRED')
    if type(value['blocking']) is not bool or not isinstance(value['budget'], dict):
        raise ValueError('WORK_ITEM_LIMITS_REQUIRED')
    if not value['acceptance_goals']:
        raise ValueError('WORK_ITEM_ACCEPTANCE_REQUIRED')
    for key in ('effects', 'mutation_scope', 'source_refs', 'acceptance_goals', 'composition'):
        if key in value and (not isinstance(value[key], list) or
                any(not isinstance(x, str) or not x for x in value[key]) or
                len(value[key]) != len(set(value[key]))):
            raise ValueError('WORK_ITEM_LIST_INVALID:'+key)
    for key in ('input_ports', 'output_ports'):
        if not isinstance(value[key], dict) or any(not isinstance(k, str) or not isinstance(v, str)
                or not k or not v for k, v in value[key].items()):
            raise ValueError('WORK_ITEM_PORT_CONTRACT_REQUIRED')
    if 'research' in value:
        research = value['research']
        if (not isinstance(research,dict) or set(research) != {'question','context_ref','source_scope'}
                or any(not isinstance(research[k],str) or not research[k].strip() for k in ('question','context_ref'))
                or not isinstance(research['source_scope'],list) or not research['source_scope']
                or not set(research['source_scope']) <= {'PROJECT_HISTORY','HUMAN_FEEDBACK','PUBLIC_WEB',
                    'PAPER','GITHUB','DOCUMENTATION','PUBLIC_EXAMPLE','OTHER'}):
            raise ValueError('RESEARCH_WORK_METADATA_INVALID')
    return deepcopy(value)


def resolve_work(value, *, contracts, implementations, variants=None):
    item = work_item(value)
    cap = item['capability_ref']
    def result(kind, reason, nodes=()):
        return {'kind': kind, 'reason': reason, 'node_ids': list(nodes),
                'work_item_id': item['work_item_id'], 'required_contract': item['required_contract']}
    if cap not in contracts:
        return result('CAPABILITY_GROWTH', 'Required semantic capability is not declared')
    if CapabilityContract(**contracts[cap]).fingerprint != item['required_contract']:
        return result('BLOCKED', 'Required contract identity differs from registered capability')
    rows = [r for r in implementations if r['capability_ref'] == cap and r.get('available')]
    exact = [r for r in rows if r.get('input_ports', {}) == item['input_ports']
             and r.get('output_ports', {}) == item['output_ports']
             and set(r.get('effects', [])) <= set(item['effects'])]
    if item.get('replace_node'):
        if item['replace_node'] not in {r['node_id'] for r in rows}:
            return result('BLOCKED', 'Replacement must identify an existing implementation')
        return result('REPLACE', 'Agent explicitly requested replacement', [item['replace_node']])
    if item.get('variant_ref'):
        variant = (variants or {}).get(item['variant_ref'])
        if not exact or not variant or variant.get('capability_ref') != cap:
            return result('BLOCKED', 'Variant is not declared for a compatible implementation')
        return result('STRATEGY_CHANGE', 'Agent selected a declared compatible variant', [exact[0]['node_id']])
    if item.get('composition'):
        by_id = {r['node_id']: r for r in implementations if r.get('available')}
        chain = [by_id.get(key) for key in item['composition']]
        ports = dict(item['input_ports'])
        if any(r is None for r in chain):
            return result('BLOCKED', 'Composition contains an unavailable implementation')
        for row in chain:
            if (any(ports.get(k) != v for k, v in row.get('input_ports', {}).items())
                    or not set(row.get('effects', [])) <= set(item['effects'])):
                return result('BLOCKED', 'Composition port or effect contract is incompatible')
            ports.update(row.get('output_ports', {}))
        if any(ports.get(k) != v for k, v in item['output_ports'].items()):
            return result('BLOCKED', 'Composition does not provide the required output ports')
        return result('COMPOSE', 'Declared chain has compatible ports and effects', item['composition'])
    if exact:
        return result('REUSE', 'Existing implementation satisfies the exact declared contract',
                      [sorted(exact, key=lambda r: r['node_id'])[0]['node_id']])
    return result('BUILD', 'Semantic capability exists; compatible implementation is absent')
