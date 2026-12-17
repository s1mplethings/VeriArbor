import json
import sys

import pytest

from tools.verify_boundary_closure import MANIFEST, main, registered_test_cases, source_identity_changes


def test_registered_profile_preserves_exact_pytest_ids(tmp_path):
    path = tmp_path / MANIFEST
    path.parent.mkdir()
    expected = [r'tests/library/test_row.py::test_case[path\other]', 'tests/unit_extra/test_api.py::test_sibling']
    exact = r'tests/library/test_row.py::test_case[path\one/a]'
    cases = [*reversed(expected), exact, exact, 'tests/unit/test_api.py::test_in_directory']
    cases[2] = r'tests\library\test_row.py::test_case[path\one/a]'
    path.write_text(json.dumps({'sources': {'source': {'test_cases': [{'nodeid': item} for item in cases]},
                                            'empty': {'test_cases': []}}}), encoding='utf-8')
    assert registered_test_cases(tmp_path, ['tests/unit/', exact]) == expected
    assert registered_test_cases(tmp_path, ['tests/unit', 'tests/library/test_row.py']) == expected[1:]


@pytest.mark.parametrize('payload', [None, 'not-json', '{}', '{"sources":{"x":{"test_cases":[{}]}}}'])
def test_manifest_failure_keeps_selected_path(tmp_path, payload):
    path = tmp_path / MANIFEST
    path.parent.mkdir()
    if payload is not None:
        path.write_text(payload, encoding='utf-8')
    with pytest.raises(ValueError) as error:
        registered_test_cases(tmp_path, ['tests'])
    assert str(path) in str(error.value)


def test_missing_explicit_roots_refuse_profile(tmp_path, monkeypatch):
    host, gateway, output = (tmp_path / name for name in ('host', 'gateway', 'output'))
    monkeypatch.setattr(sys, 'argv', ['verify_boundary_closure', '--profile', 'full', '--output', str(output),
                                     '--host-root', str(host), '--gateway-root', str(gateway)])
    assert main() == 2
    receipt = json.loads((output / 'TestReceipt.json').read_bytes())
    assert receipt['passed'] is False and not receipt['commands']
    assert receipt['roots']['host'] == str(host) and receipt['roots']['gateway'] == str(gateway)
    assert str(host / MANIFEST) in receipt['missing_prerequisites']


def test_source_drift_preserves_domains_and_exact_hashes():
    before = {'host/src/a.py': 'host-v1', 'core/src/a.py': 'core-v1', 'core/src/same.py': 'same'}
    after = {'gateway/src/a.py': 'gateway-v1', 'core/src/a.py': 'core-v2', 'core/src/same.py': 'same'}
    copy = before.copy()
    assert source_identity_changes(before, after) == [
        {'path': 'core/src/a.py', 'before': 'core-v1', 'after': 'core-v2'},
        {'path': 'gateway/src/a.py', 'before': None, 'after': 'gateway-v1'},
        {'path': 'host/src/a.py', 'before': 'host-v1', 'after': None},
    ]
    assert before == copy and source_identity_changes(before, before) == []


def test_drift_keeps_green_component_checks_from_granting_profile(tmp_path, monkeypatch):
    from tools import verify_boundary_closure as verifier

    host, gateway, output = (tmp_path / name for name in ('host', 'gateway', 'evidence'))
    (host / 'tests').mkdir(parents=True)
    (gateway / 'src').mkdir(parents=True)
    snapshots = iter([{'host/test.py': 'first'}, {'host/test.py': 'second'}])
    monkeypatch.setattr(verifier, 'identity', lambda *roots: next(snapshots))
    monkeypatch.setattr(verifier.subprocess, 'call', lambda *args, **kwargs: 0)
    monkeypatch.setattr(sys, 'argv', ['verify_boundary_closure', '--profile', 'request', '--output', str(output),
                                     '--host-root', str(host), '--gateway-root', str(gateway),
                                     '--core-python', sys.executable])
    assert main() == 1
    receipt = json.loads((output / 'TestReceipt.json').read_bytes())
    assert not receipt['passed'] and receipt['source_change_count'] == 1
    assert json.loads((output / receipt['source_changes']).read_bytes()) == [
        {'path': 'host/test.py', 'before': 'first', 'after': 'second'}]

def test_offline_profile_uses_selected_interpreter_and_gateway_source(tmp_path, monkeypatch):
    import os
    from tools import verify_boundary_closure as profile

    host, gateway, output, core_python = (
        tmp_path / name for name in ('host', 'gateway', 'output', 'core-python.exe')
    )
    (host / 'tests').mkdir(parents=True)
    (gateway / 'src').mkdir(parents=True)
    core_python.touch()
    monkeypatch.setattr(sys, 'argv', ['verify_boundary_closure', '--profile', 'request', '--output', str(output),
                                     '--host-root', str(host), '--gateway-root', str(gateway),
                                     '--core-python', str(core_python)])
    calls = []

    def run(command, *, cwd, env, **options):
        calls.append((command[0], cwd, env['PYTHONPATH'].split(os.pathsep)))
        return 0

    monkeypatch.setattr(profile.subprocess, 'call', run)
    assert main() == 0
    assert calls[1][0] == str(core_python)
    assert calls[0][2] == [str(profile.ROOT / 'tools/offline_guard'), str(profile.ROOT / 'src'),
                          str(host), str(gateway / 'src')]
    receipt = json.loads((output / 'TestReceipt.json').read_bytes())
    assert receipt['roots']['gateway'] == str(gateway)
    assert receipt['commands'][1]['command'][0] == str(core_python)


def test_profile_refuses_an_archived_host_override_of_gateway_source(tmp_path, monkeypatch):
    from tools import verify_boundary_closure as profile

    host, gateway, fallback, output = (
        tmp_path / name for name in ('host', 'gateway', 'fallback', 'output')
    )
    for directory in (host / 'tests/providers', gateway / 'src', fallback / 'src'):
        directory.mkdir(parents=True)
    ingress = host / 'tests/providers/test_text_wire_preflight.py'
    ingress.write_text(f"sys.path.insert(0, {(fallback / 'src').as_posix()!r})", encoding='utf-8')
    monkeypatch.setattr(profile, 'GATEWAY', fallback)
    monkeypatch.setattr(sys, 'argv', ['verify_boundary_closure', '--output', str(output),
                                     '--host-root', str(host), '--gateway-root', str(gateway),
                                     '--core-python', sys.executable])
    assert main() == 2
    receipt = json.loads((output / 'TestReceipt.json').read_bytes())
    assert receipt['competing_gateway_source'] == str(fallback / 'src')
    assert not receipt['commands']
