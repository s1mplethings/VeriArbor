"""Read-only adapter: observations only; Host RootCheck issues the receipt."""
import argparse,json,hashlib
from pathlib import Path
from check_result import read_oracle,expected_summary,validate_summary,validate_catalog,read_json,InvalidArtifact

def main():
    p=argparse.ArgumentParser();p.add_argument('--workspace',type=Path,required=True)
    p.add_argument('--executions-json');p.add_argument('--expect-invalid',action='store_true');p.add_argument('--requirements-json')
    p.add_argument('--revision',choices=['v1','v2','v3'],required=True)
    p.add_argument('--catalog',action='store_true');p.add_argument('--baseline',type=Path,required=True)
    p.add_argument('--baseline-sha256',required=True);p.add_argument('--boundary',type=Path);p.add_argument('--boundary-sha256');a=p.parse_args()
    checks={};reasons={}
    def check(key,action):
        try:action();checks[key]=True
        except (ValueError,FileNotFoundError,IsADirectoryError,UnicodeError) as e:checks[key]=False;reasons[key]=str(e)
    def require(ok,why):
        if not ok:raise InvalidArtifact(why)
    def documented_command(execution,text):
        import shlex
        specification=execution['specification']
        expected=[specification['entrypoint'],*[arg.replace('{input}',specification['input_path']).replace('{output}',specification['output_name']) for arg in specification['argv']]]
        for block in text.split('```')[1::2]:
            for line in block.splitlines():
                try:tokens=shlex.split(line)
                except ValueError:continue
                if tokens and Path(tokens[0]).name.lower() in {'python','python3','python.exe','python3.exe','py','py.exe'}:
                    rest=tokens[1:]
                    if rest and rest[0]=='-3':rest=rest[1:]
                    if rest==expected:return
        raise InvalidArtifact('USAGE command does not match the declared actual invocation')
    try:
        raw=a.baseline.read_bytes()
        if hashlib.sha256(raw).hexdigest()!=a.baseline_sha256:raise ValueError('frozen oracle baseline identity changed')
        current=json.loads(a.requirements_json) if a.requirements_json else None
        if current and 'ST-SHIPPING' in current:a.revision=current['ST-SHIPPING'].get('revision',a.revision).lower()
        if a.expect_invalid:
            def invalid():
                try:read_oracle(raw)
                except (ValueError,UnicodeError):pass
                else:raise InvalidArtifact('controller invalid case is valid')
                execution=json.loads(a.executions_json or '{}').get('orders-current')
                require(execution is not None,'required invalid CLI invocation missing')
                require(execution['returncode'] in execution['specification']['expected_exit_codes'] and execution['returncode']!=0,'invalid input accepted')
                require(execution['inputs_unchanged'] and execution['existing_output_preserved'],'invalid invocation changed input or previous output')
                require(bool(execution['stderr']),'invalid input has no diagnostic')
            check('ST-ORDERS',invalid)
            print(json.dumps({'requirements':checks,'reasons':reasons}));return 0
        rows=read_oracle(raw);expected=expected_summary(rows,a.revision)
        check('ST-ORDERS',lambda:require((a.workspace/'inputs/orders.csv').read_bytes()==raw,'input bytes changed'))
        check('ST-SHIPPING',lambda:validate_summary(read_json(a.workspace/'summary.json'),expected))
        def docs():
            text=(a.workspace/'USAGE.md').read_text(encoding='utf-8')
            require('examples/current-summary.json' in text,'USAGE must reference actual current example')
            require('```' in text,'USAGE must include a reproducible command block')
            validate_summary(read_json(a.workspace/'examples/current-summary.json'),expected)
        check('ST-DOC',docs)
        if a.executions_json is not None:
            executions=json.loads(a.executions_json)
            def cli_result():
                require('orders-current' in executions,'required CLI execution not observed')
                execution=executions['orders-current']
                require(execution['returncode']==0,'CLI returned nonzero')
                require(execution['inputs_unchanged'] is True,'CLI changed declared input or program')
                require(execution['fresh_output'] is True,'CLI produced no fresh output')
                from check_result import unique_object,invalid_constant
                actual=json.loads(execution['output_text'],object_pairs_hook=unique_object,parse_constant=invalid_constant)
                validate_summary(actual,expected)
            for key in ('ST-ORDERS','ST-SHIPPING','ST-DOC'):
                if checks.get(key):check(key,cli_result)
            if checks.get('ST-DOC'):
                check('ST-DOC',lambda:documented_command(executions['orders-current'],(a.workspace/'USAGE.md').read_text(encoding='utf-8')))
            conditions=current.get('ST-ORDERS',{}).get('observable_conditions',{}) if current else {}
            if isinstance(conditions,dict) and conditions.get('finite_boundary_input'):
                def boundary_result():
                    require(a.boundary is not None,'frozen boundary input missing')
                    boundary=a.boundary.read_bytes()
                    require(hashlib.sha256(boundary).hexdigest()==a.boundary_sha256,'frozen boundary identity changed')
                    execution=executions.get('orders-boundary')
                    require(execution is not None,'required boundary invocation missing')
                    require(execution['invocation_input_sha256']==a.boundary_sha256,'wrong boundary input')
                    require(execution['returncode']==0 and execution['inputs_unchanged'] and execution['fresh_output'],'boundary invocation failed')
                    from check_result import unique_object,invalid_constant
                    validate_summary(json.loads(execution['output_text'],object_pairs_hook=unique_object,parse_constant=invalid_constant),expected_summary(read_oracle(boundary),a.revision))
                for key in ('ST-ORDERS','ST-SHIPPING'):
                    if checks.get(key):check(key,boundary_result)
            requires_empty=isinstance(conditions,dict) and conditions.get('reject_empty_input') is True
            if requires_empty and checks.get('ST-ORDERS'):
                def reject_empty():
                    execution=executions.get('orders-empty-input')
                    require(execution is not None,'required empty-input invocation missing')
                    header=raw.decode('utf-8').splitlines()[0]+'\n'
                    require(execution.get('invocation_input_sha256')==hashlib.sha256(header.encode('utf-8')).hexdigest(),'wrong empty-input observation')
                    require(execution['returncode']!=0 and execution['returncode'] in execution['specification']['expected_exit_codes'] and execution['inputs_unchanged'] and execution['existing_output_preserved'] and bool(execution['stderr']),
                        'empty input must fail with diagnostic and preserve input/prior output')
                check('ST-ORDERS',reject_empty)
        if a.catalog or (current and 'ST-CATALOG' in current):
            check('ST-CATALOG',lambda:validate_catalog(read_json(a.workspace/'catalog.json'),sorted({r['sku'] for r in rows})))
            if a.executions_json is not None and checks.get('ST-CATALOG'):
                def catalog_execution():
                    execution=json.loads(a.executions_json).get('catalog-current')
                    require(execution is not None,'catalog CLI observation missing')
                    require(execution['returncode']==0 and execution['inputs_unchanged'] and execution['fresh_output'],'catalog invocation invalid')
                    validate_catalog(json.loads(execution['output_text']),sorted({r['sku'] for r in rows}))
                    usage=a.workspace/Path(execution['specification']['entrypoint']).parent/'USAGE.md'
                    documented_command(execution,usage.read_text(encoding='utf-8'))
                check('ST-CATALOG',catalog_execution)
        if current:checks={key:value for key,value in checks.items() if key in current}
        print(json.dumps({'requirements':checks,'reasons':reasons,'scope':'read-only artifacts plus Host-authenticated fresh CLI observations when declared'}))
        return 0
    except Exception as e:
        print(json.dumps({'error':type(e).__name__+': '+str(e),'requirements':{}}));return 2
if __name__=='__main__':raise SystemExit(main())
