"""Prepare exactly one Persona Memory Engine goal-driven run. No Provider calls."""
import argparse
import hashlib
import json
from pathlib import Path


def sha(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def configuration(destination):
    here = Path(__file__).resolve().parent
    story_sha = sha(here / 'PROJECT.md')
    interface_sha = sha(here / 'INTERFACE.md')
    return {
        'project_id': 'persona-memory', 'run_id': 'continuous-one',
        'root_goal': '交付一个本地持久化记忆管理模块：新增、查询、修订事实，保留历史与来源，局部变化隔离，并提供可复用调用接口。',
        'run_root': str(destination / 'run'), 'requirements': {
            key: {'must': True, 'description': description, 'story_ref': 'story.md#' + story,
                  'revision': '1', 'source': {'path': 'story.md', 'sha256': story_sha}}
            for key, description, story in [
                ('R-MEM-01', '能够接收并持久化结构化事实，区分不同对象的事实', 'R-MEM-01'),
                ('R-MEM-02', '能够查询指定对象的当前有效事实，不存在时返回未找到而非虚构', 'R-MEM-02'),
                ('R-MEM-03', '修订后新事实成为当前有效事实，旧事实不再被当作当前', 'R-MEM-03'),
                ('R-MEM-04', '修订后能够查询原事实及其历史变化，不覆盖丢弃历史', 'R-MEM-04'),
                ('R-MEM-05', '能够追踪事实来源，修订后新旧来源仍可区分', 'R-MEM-05'),
                ('R-MEM-06', '重启后当前事实、历史、来源关联保持正确', 'R-MEM-06'),
                ('R-MEM-07', '修订一条事实不无依据改变其他事实、对象、历史或来源', 'R-MEM-07'),
                ('R-MEM-08', '提供稳定可复用接口、使用说明、示例与错误处理', 'R-MEM-08')]},
        'inputs_and_workspace': {'workspace': str(destination / 'product'), 'inputs': []},
        'seed_artifacts': [
            {'source': str(here / source), 'destination': target, 'sha256': sha(here / source),
             'provenance': 'User-supplied project context; not a generated capability or verified output'}
            for source, target in [('PROJECT.md', 'story.md'), ('INTERFACE.md', 'INTERFACE.md'),
                                   ('growth.json', 'growth.json')]],
        'project_document': 'story.md', 'growth_constraints': 'growth.json',
        'context_documents': [
            {'path': 'story.md', 'roles': ['worker'], 'requirement_refs': ['R-MEM-01', 'R-MEM-02', 'R-MEM-03', 'R-MEM-04', 'R-MEM-05', 'R-MEM-06', 'R-MEM-07', 'R-MEM-08'],
             'required': True, 'sha256': story_sha, 'revision': '1', 'file_purpose': 'Canonical user story and business requirements'},
            {'path': 'INTERFACE.md', 'roles': ['worker'], 'requirement_refs': ['R-MEM-08'],
             'required': True, 'sha256': interface_sha, 'revision': '1', 'file_purpose': 'Frozen external CLI/JSON interface contract'},
        ],
        'completion': {'checker_path': str(here / 'checker.py'), 'checker_sha256': sha(here / 'checker.py'),
                       'checker_args': ['--revision', '1'], 'valid_exit_codes': [0, 1], 'timeout_seconds': 60,
                       'description': 'Independent CLI/JSON memory-engine behavior checks across add/query/revise/history/sources',
                       'public_acceptance_interface': {'command': 'python memory_engine.py <command> <json>',
                                                       'output': 'JSON object; see INTERFACE.md'}},
        'resource_and_effect_limits': {
            'authorization_reference': None, 'billing_mode': 'api_estimated_with_frozen_upper_rates',
            'currency': 'CNY', 'pricing_reference': None, 'max_api_calls': 12, 'max_input_tokens': 300000,
            'max_output_tokens': 32000, 'max_estimated_cost': None, 'input_cost_per_million': None,
            'output_cost_per_million': None, 'max_seconds': 3600, 'max_planning_decisions': 8, 'max_calls_per_leaf': 5,
            'max_parallel': 1, 'allowed_egress': ['sanitized synthetic inputs'],
            'models': {'planner': {'model': 'deepseek', 'model_id': 'deepseek-flash',
                                   'max_output_tokens': 4096, 'timeout_seconds': 90,
                                   'temperature': 0.0, 'reasoning_effort': 'none'},
                       'worker': {'model': 'deepseek', 'model_id': 'deepseek-flash',
                                  'max_output_tokens': 8192, 'timeout_seconds': 120,
                                  'temperature': 0.0, 'reasoning_effort': 'none'}}},
    }


if __name__ == '__main__':
    parser = argparse.ArgumentParser()
    parser.add_argument('--destination', type=Path, required=True)
    parser.add_argument('--authorization', type=Path, help='Explicit task-specific limits and model routes; never credentials')
    args = parser.parse_args()
    destination = args.destination.resolve()
    destination.mkdir(parents=True, exist_ok=True)
    config = configuration(destination)
    if args.authorization:
        override = json.loads(args.authorization.read_text(encoding='utf-8'))
        if set(override) - set(config['resource_and_effect_limits']):
            raise ValueError('unknown authorization field')
        config['resource_and_effect_limits'].update(override)
    path = destination / 'config.json'
    if path.exists():
        raise ValueError('preserve existing configuration; choose unused preparation directory')
    path.write_text(json.dumps(config, ensure_ascii=False, indent=2), encoding='utf-8')
    print(json.dumps({'config': str(path), 'provider_calls': 0, 'status': 'PREPARED_NOT_EXECUTED'}))
