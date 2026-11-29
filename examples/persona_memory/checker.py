"""Persona Memory Engine — 独立业务验收（冻结的隐藏测试）。

本文件是独立 Checker，不是业务实现。它只通过 INTERFACE.md 冻结的 CLI/JSON 接口
实际调用工作区内的 `memory_engine.py`，验证真实业务行为。它不替业务实现完成任何
记忆管理逻辑，也不依赖 Agent 自述、文件数量、退出码或 Agent 自己生成的测试。
"""
import argparse
import json
import sys
import tempfile
import subprocess
from pathlib import Path


def _run(engine, cwd, command, payload):
    """Invoke the delivered CLI in a given cwd; return (exit_code, parsed_stdout, raw_stdout)."""
    completed = subprocess.run(
        [sys.executable, str(engine), command, json.dumps(payload, ensure_ascii=False)],
        cwd=str(cwd), text=True, encoding='utf-8', capture_output=True, timeout=20)
    try:
        parsed = json.loads(completed.stdout) if completed.stdout.strip() else None
    except ValueError:
        parsed = None
    return completed.returncode, parsed, completed.stdout


def _ok(returncode, parsed):
    return returncode == 0 and isinstance(parsed, dict)


def check(workspace, revision):
    workspace = Path(workspace)
    engine = workspace / 'memory_engine.py'
    checks = {'R-MEM-01': True, 'R-MEM-02': True, 'R-MEM-03': True,
              'R-MEM-04': True, 'R-MEM-05': True, 'R-MEM-06': True,
              'R-MEM-07': True, 'R-MEM-08': True}
    cases = []

    # ---------- 场景 A：基本持久化（R-MEM-01, R-MEM-06） ----------
    with tempfile.TemporaryDirectory() as tmp:
        cwd = Path(tmp)
        rc1, out1, _ = _run(engine, cwd, 'add', {'object': 'alice', 'attribute': 'city', 'value': 'Beijing', 'source': 'chat-1'})
        rc2, out2, _ = _run(engine, cwd, 'add', {'object': 'alice', 'attribute': 'age', 'value': '30', 'source': 'chat-1'})
        rc3, out3, _ = _run(engine, cwd, 'add', {'object': 'bob', 'attribute': 'city', 'value': 'Shanghai', 'source': 'doc-1'})
        # 关闭并重新启动（新子进程，同一 CWD）
        rc4, out4, _ = _run(engine, cwd, 'query', {'object': 'alice'})
        rc5, out5, _ = _run(engine, cwd, 'query', {'object': 'bob'})
        added_ok = all(_ok(r, o) for r, o in ((rc1, out1), (rc2, out2), (rc3, out3)))
        persisted = (_ok(rc4, out4) and out4.get('found') is True
                     and {(f['attribute'], f['value']) for f in out4.get('facts', [])}
                     == {('city', 'Beijing'), ('age', '30')}
                     and _ok(rc5, out5) and out5.get('found') is True
                     and {(f['attribute'], f['value']) for f in out5.get('facts', [])}
                     == {('city', 'Shanghai')})
        checks['R-MEM-01'] &= added_ok
        checks['R-MEM-06'] &= persisted
        cases.append({'scenario': 'A 基本持久化', 'added_ok': added_ok, 'persisted': persisted})

    # ---------- 场景 B：事实变化（R-MEM-03, R-MEM-04） ----------
    with tempfile.TemporaryDirectory() as tmp:
        cwd = Path(tmp)
        _run(engine, cwd, 'add', {'object': 'alice', 'attribute': 'city', 'value': 'Beijing', 'source': 'chat-1'})
        rc_r, out_r, _ = _run(engine, cwd, 'revise', {'object': 'alice', 'attribute': 'city', 'value': 'Shanghai', 'source': 'chat-2'})
        _, out_q, _ = _run(engine, cwd, 'query', {'object': 'alice', 'attribute': 'city'})
        _, out_h, _ = _run(engine, cwd, 'history', {'object': 'alice', 'attribute': 'city'})
        current_is_new = (_ok(rc_r, out_r) and out_q.get('found') is True
                          and out_q['facts'][0]['value'] == 'Shanghai')
        history_preserved = (isinstance(out_h, dict)
                             and [v['value'] for v in out_h.get('versions', [])] == ['Beijing', 'Shanghai'])
        checks['R-MEM-03'] &= current_is_new
        checks['R-MEM-04'] &= history_preserved
        cases.append({'scenario': 'B 事实变化', 'current_is_new': current_is_new, 'history_preserved': history_preserved})

    # ---------- 场景 C：来源追踪（R-MEM-05） ----------
    with tempfile.TemporaryDirectory() as tmp:
        cwd = Path(tmp)
        _run(engine, cwd, 'add', {'object': 'alice', 'attribute': 'city', 'value': 'Beijing', 'source': 'chat-1'})
        _run(engine, cwd, 'revise', {'object': 'alice', 'attribute': 'city', 'value': 'Shanghai', 'source': 'doc-2'})
        _, out_s, _ = _run(engine, cwd, 'sources', {'object': 'alice', 'attribute': 'city'})
        _, out_h, _ = _run(engine, cwd, 'history', {'object': 'alice', 'attribute': 'city'})
        sources_ok = (isinstance(out_s, dict) and sorted(out_s.get('sources', [])) == ['chat-1', 'doc-2'])
        old_source_traced = (isinstance(out_h, dict)
                             and out_h.get('versions', [{}])[0].get('source') == 'chat-1'
                             and out_h.get('versions', [{}])[-1].get('source') == 'doc-2')
        checks['R-MEM-05'] &= (sources_ok and old_source_traced)
        cases.append({'scenario': 'C 来源追踪', 'sources_ok': sources_ok, 'old_source_traced': old_source_traced})

    # ---------- 场景 D：对象隔离（R-MEM-02, R-MEM-07） ----------
    with tempfile.TemporaryDirectory() as tmp:
        cwd = Path(tmp)
        _run(engine, cwd, 'add', {'object': 'alice', 'attribute': 'city', 'value': 'Beijing', 'source': 'chat-1'})
        _run(engine, cwd, 'add', {'object': 'bob', 'attribute': 'city', 'value': 'Shanghai', 'source': 'doc-1'})
        _run(engine, cwd, 'revise', {'object': 'alice', 'attribute': 'city', 'value': 'Guangzhou', 'source': 'chat-3'})
        _, out_bob, _ = _run(engine, cwd, 'query', {'object': 'bob', 'attribute': 'city'})
        bob_unchanged = (_ok(0, out_bob) and out_bob.get('found') is True
                         and out_bob['facts'][0]['value'] == 'Shanghai')
        checks['R-MEM-02'] &= bob_unchanged
        checks['R-MEM-07'] &= bob_unchanged
        cases.append({'scenario': 'D 对象隔离', 'bob_unchanged': bob_unchanged})

    # ---------- 场景 E：局部修订隔离（R-MEM-07） ----------
    with tempfile.TemporaryDirectory() as tmp:
        cwd = Path(tmp)
        for attr, val in [('city', 'Beijing'), ('age', '30'), ('email', 'a@x.com')]:
            _run(engine, cwd, 'add', {'object': 'alice', 'attribute': attr, 'value': val, 'source': 'chat-1'})
        _run(engine, cwd, 'revise', {'object': 'alice', 'attribute': 'city', 'value': 'Shanghai', 'source': 'chat-2'})
        _, out_all, _ = _run(engine, cwd, 'query', {'object': 'alice'})
        _, out_age_h, _ = _run(engine, cwd, 'history', {'object': 'alice', 'attribute': 'age'})
        others_unchanged = (_ok(0, out_all)
                            and {(f['attribute'], f['value']) for f in out_all.get('facts', [])}
                            == {('city', 'Shanghai'), ('age', '30'), ('email', 'a@x.com')}
                            and [v['version'] for v in out_age_h.get('versions', [])] == [1])
        checks['R-MEM-07'] &= others_unchanged
        cases.append({'scenario': 'E 局部修订隔离', 'others_unchanged': others_unchanged})

    # ---------- 场景 F：异常输入（R-MEM-02, R-MEM-08） ----------
    with tempfile.TemporaryDirectory() as tmp:
        cwd = Path(tmp)
        _run(engine, cwd, 'add', {'object': 'alice', 'attribute': 'city', 'value': 'Beijing', 'source': 'chat-1'})
        missing_field = _run(engine, cwd, 'add', {'object': 'alice', 'attribute': 'city', 'value': 'x'})[0] != 0  # 缺 source
        _, out_missing, _ = _run(engine, cwd, 'query', {'object': 'nobody'})
        query_missing = (_ok(0, out_missing) and out_missing.get('found') is False
                         and out_missing.get('facts') == [])
        revise_missing = _run(engine, cwd, 'revise', {'object': 'nobody', 'attribute': 'city', 'value': 'x', 'source': 's'})[0] != 0
        # 修订不存在后，不应创建新事实
        _, out_after_bad_revise, _ = _run(engine, cwd, 'query', {'object': 'nobody'})
        no_phantom = (_ok(0, out_after_bad_revise) and out_after_bad_revise.get('found') is False)
        checks['R-MEM-02'] &= query_missing
        checks['R-MEM-08'] &= (missing_field and query_missing and revise_missing and no_phantom)
        cases.append({'scenario': 'F 异常输入', 'missing_field_rejected': missing_field,
                      'query_missing': query_missing, 'revise_missing_rejected': revise_missing,
                      'no_phantom': no_phantom})

    return {
        'requirements': checks,
        'basis': 'INTERFACE.md CLI/JSON 契约；场景 A-F 独立枚举；合成测试数据',
        'revision': revision,
        'cases': cases,
    }


if __name__ == '__main__':
    parser = argparse.ArgumentParser()
    parser.add_argument('--workspace', type=Path, required=True)
    parser.add_argument('--revision', type=int, choices=[1], default=1)
    args = parser.parse_args()
    result = check(args.workspace, args.revision)
    print(json.dumps(result, ensure_ascii=False))
    sys.exit(0 if all(result['requirements'].values()) else 1)
