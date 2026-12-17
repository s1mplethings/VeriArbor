"""Offline Windows boundary profiles. A failed profile never grants closure."""
from pathlib import Path
import argparse, hashlib, json, os, subprocess, sys, time

ROOT=Path(__file__).resolve().parents[1]
HOST=Path('F:/CGKN-LeanLoop-V1-20261101')
GATEWAY=Path('D:/cgkn-provider-api-lab')
MANIFEST = Path('governance/test_coverage_manifest.json')


def _normalize_nodeid(value):
    filename, separator, suffix = value.partition('::')
    return filename.replace('\\', '/') + separator + suffix


def registered_test_cases(host_root, targets):
    """Select uncovered manifest node IDs without changing pytest parameter IDs."""
    path = Path(host_root) / MANIFEST
    try:
        with path.open(encoding='utf-8') as stream:
            manifest = json.load(stream)
        sources = manifest.get('sources') if isinstance(manifest, dict) else None
        if not isinstance(sources, dict):
            raise ValueError('expected a sources mapping')
        mapped = set()
        for source, row in sources.items():
            cases = row.get('test_cases') if isinstance(row, dict) else None
            if not isinstance(cases, list):
                raise ValueError(f'{source!r} has no test_cases list')
            for case in cases:
                nodeid = case.get('nodeid') if isinstance(case, dict) else None
                if not isinstance(nodeid, str) or not nodeid.strip():
                    raise ValueError(f'{source!r} has a case without a nodeid')
                mapped.add(_normalize_nodeid(nodeid))
    except (OSError, ValueError) as error:
        raise ValueError(f'Cannot load coverage manifest {path}: {error}') from error

    selected = {_normalize_nodeid(str(target)) for target in targets}
    directories = tuple(target.rstrip('/') + '/' for target in selected if '::' not in target)
    uncovered = []
    for nodeid in sorted(mapped - selected):
        filename = nodeid.partition('::')[0]
        if filename not in selected and not filename.startswith(directories):
            uncovered.append(nodeid)
    return uncovered

def identity(host_root, gateway_root):
    rows={}
    for label,root,folders in [('core',ROOT,['src','tests','tools','examples','docs']),('host',host_root,['cgkn','tests','config','scripts','experiments','tools','contracts','governance','docs']),('gateway',gateway_root,['src','tests','docs'])]:
        for folder in folders:
            for path in sorted((root/folder).rglob('*')):
                if path.is_file() and '__pycache__' not in path.parts and path.suffix in {'.py','.json','.toml','.yaml','.yml','.ps1','.sh','.md','.csv','.txt'}:
                    rows[label+'/'+path.relative_to(root).as_posix()]=hashlib.sha256(path.read_bytes()).hexdigest()
        for name in ['AGENTS.md','pyproject.toml','pytest.ini','conftest.py']:
            path=root/name
            if path.is_file():rows[label+'/'+name]=hashlib.sha256(path.read_bytes()).hexdigest()
    for path in [ROOT/'.agents/skills/veriarbor-boundary-closure/SKILL.md',ROOT/'reports/generic-boundary-closure-v1/contract.json']:
        rows['core/'+path.relative_to(ROOT).as_posix()]=hashlib.sha256(path.read_bytes()).hexdigest()
    return rows


def source_identity_changes(before, after):
    """Describe drift using the exact package-relative keys from the two manifests."""
    return [{'path': path, 'before': before.get(path), 'after': after.get(path)}
            for path in sorted(before.keys() | after.keys()) if before.get(path) != after.get(path)]


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--profile',choices=['request','full'],default='request')
    parser.add_argument('--output',type=Path,required=True)
    parser.add_argument('--host-root',type=Path,default=HOST,help='explicit Host checkout for the declared profile')
    parser.add_argument('--gateway-root',type=Path,default=GATEWAY,help='explicit Gateway checkout for the full profile')
    parser.add_argument('--core-python',type=Path,default=ROOT/'.venv/Scripts/python.exe',
                        help='installed Core test interpreter for the declared profile')
    args=parser.parse_args();out=args.output.resolve();out.mkdir(parents=True,exist_ok=False)
    host_root,gateway_root=args.host_root.resolve(),args.gateway_root.resolve()
    roots={'core':str(ROOT),'host':str(host_root),'gateway':str(gateway_root)}
    receipt=dict(task='VERIARBOR_GENERIC_BOUNDARY_CLOSURE_V1',profile=args.profile,roots=roots,
                 closure_qualification='NOT_GRANTED: test profile alone does not establish C01-C10')
    core_python=args.core_python.resolve()
    directories=[host_root/'tests',gateway_root/'src']
    files=[core_python]
    if args.profile=='full':
        directories.append(gateway_root/'tests')
        files.append(host_root/MANIFEST)
    missing=[str(path) for path in directories if not path.is_dir()]
    missing.extend(str(path) for path in files if not path.is_file())
    if missing:
        receipt.update(passed=False,commands=[],missing_prerequisites=missing)
        (out/'TestReceipt.json').write_text(json.dumps(receipt,indent=2),encoding='utf-8')
        print('Missing profile prerequisites:',*missing,sep='\n',file=sys.stderr)
        return 2
    # The archived ingress test prepends a fixed Gateway source before importing.
    # An extant fallback at that path would bypass the explicitly identified tree.
    gateway_fallback = GATEWAY.resolve() / 'src'
    legacy_ingress = host_root / 'tests/providers/test_text_wire_preflight.py'
    if (gateway_fallback != gateway_root / 'src' and gateway_fallback.is_dir()
            and legacy_ingress.is_file()
            and str(gateway_fallback.as_posix()).casefold() in legacy_ingress.read_text(encoding='utf-8').casefold()):
        receipt.update(passed=False, commands=[], competing_gateway_source=str(gateway_fallback))
        (out/'TestReceipt.json').write_text(json.dumps(receipt,indent=2),encoding='utf-8')
        print(f'Archived Host test would bypass the selected Gateway source: {gateway_fallback}', file=sys.stderr)
        return 2
    before=identity(host_root,gateway_root)
    (out/'source-identity.json').write_text(json.dumps(before,indent=2),encoding='utf-8')
    env=dict(os.environ)
    guard=ROOT/'tools/offline_guard'
    env['CGKN_OFFLINE_GUARD_PATH']=str(guard)
    env['PYTHONPATH']=os.pathsep.join(map(str,[guard,ROOT/'src',host_root,gateway_root/'src']))
    env['PATH']='D:/anaconda;D:/anaconda/Library/bin;D:/anaconda/Scripts;'+env['PATH']
    env['CGKN_PYTEST_PROGRESS']='0'
    request=['tests/providers/test_default_request_packing.py','tests/providers/test_gateway_client.py','tests/providers/test_text_wire_preflight.py','tests/protocol/test_adaptive_context.py']
    host=request if args.profile=='request' else ['tests/providers','tests/protocol','tests/agent','tests/project_agent','tests/runtime','tests/state','tests/executors','tests/execution','tests/architecture','tests/test_provider_api_budget.py','tests/application/test_goal_driven.py']
    host=[*host,'tests/application/test_generic_gateway_chain.py']
    if args.profile=='full':
        host += ['tests/application/test_dual_tree_integration.py','tests/application/test_current_evidence.py']
        host += [p.relative_to(host_root).as_posix() for p in sorted((host_root/'tests/application').glob('test_refactor_*.py'))]
        host += ['tests/application/software_project','tests/test_artifact_driven_kernel.py',
                 'tests/test_provider_transport.py','tests/project_isolation','tests/experiments',
                 'tests/test_leanloop.py','tests/test_veriarbor_substitution_provenance.py']
        # The normal full profile must execute every registered behavioral proof,
        # including proofs located outside the conventional kernel directories.
        try:
            host.extend(registered_test_cases(host_root, host))
        except ValueError as error:
            receipt.update(passed=False, commands=[], invalid_manifest=str(error))
            (out/'TestReceipt.json').write_text(json.dumps(receipt,indent=2),encoding='utf-8')
            print(error,file=sys.stderr)
            return 2
    commands=[('host',host_root,['D:/anaconda/python.exe','-m','pytest',*host,'--run-profile-marked','-m','not live_provider and not provider and not stress and not soak and not benchmark and not longrun and not long_journey','-q']),
        ('core',ROOT,[str(core_python),'-m','pytest','tests','-q'])]
    if args.profile=='full':
        commands.append(('gateway',gateway_root,['D:/anaconda/python.exe','-m','pytest','tests','-q','-p','no:pytest-qt','-p','no:opik','-p','no:langsmith','-p','no:dash']))
        commands.append(('product-direction',host_root,['D:/anaconda/python.exe','scripts/product_direction_gate.py']))
        commands.append(('architecture',host_root,['D:/anaconda/python.exe','scripts/kernel_architecture_gate.py']))
        commands.append(('test-coverage',host_root,['D:/anaconda/python.exe','scripts/test_architecture_gate.py']))
    results=[]
    for label,cwd,cmd in commands:
        if label in {'host','core','gateway'}:cmd += ['--junitxml='+str(out/(label+'.xml')), '--basetemp='+str(out/(label+'-work'))]
        print('Running',label,flush=True);started=time.time()
        with (out/(label+'.log')).open('w',encoding='utf-8') as log:
            code=subprocess.call(cmd,cwd=cwd,env=env,stdout=log,stderr=subprocess.STDOUT)
        results.append(dict(component=label,cwd=str(cwd),command=cmd,exit_code=code,seconds=time.time()-started))
        print(label,code,flush=True)
    changes=source_identity_changes(before,identity(host_root,gateway_root))
    unchanged=not changes
    if changes:
        (out/'source-changes.json').write_text(json.dumps(changes,indent=2),encoding='utf-8')
        receipt.update(source_changes='source-changes.json',source_change_count=len(changes))
    receipt.update(commands=results,source_unchanged=unchanged,
        source_identity_sha256=hashlib.sha256(json.dumps(before,sort_keys=True).encode()).hexdigest(),
        passed=unchanged and all(r['exit_code']==0 for r in results))
    (out/'TestReceipt.json').write_text(json.dumps(receipt,indent=2),encoding='utf-8')
    return 0 if receipt['passed'] else 1

if __name__=='__main__':raise SystemExit(main())
