"""Independent story oracle. It never supplies or repairs the business algorithm."""
import argparse
import hashlib
import json
from pathlib import Path
import subprocess
import sys
import tempfile


def check(workspace, revision):
    root=Path(__file__).parent
    expected=[
        ('records.csv',3 if revision==1 else 2,33 if revision==1 else 23,
         {'math':25 if revision==1 else 15,'network':8},
         {(5,'invalid_minutes')} | ({(2,'superseded')} if revision==2 else set())),
        ('boundary.csv',3 if revision==1 else 2,10,{'math':4,'network':6},
         {(5,'invalid_minutes'),(6,'invalid_minutes')} | ({(2,'superseded')} if revision==2 else set())),
    ]
    try:
        project=(workspace/'PROJECT.md').read_text(encoding='utf-8')
        agents=(workspace/'AGENTS.md').read_text(encoding='utf-8')
        example=json.loads((workspace/'example-output.json').read_text(encoding='utf-8'))
        docs=all(term in project for term in ('python main.py','story.md','UNKNOWN')) and 'story.md' in agents and 'checker' in agents.lower()
        docs=docs and isinstance(example,dict) and (example.get('count'),example.get('total_minutes'),example.get('by_subject'))==expected[0][1:4]
    except (OSError,ValueError):docs=False
    checks={'R-SUM':True,'R-DIAG':True,'R-INPUT':True,'R-DOC':bool(docs)}
    cases=[]
    for name,count,total,subjects,diagnostics in expected:
        with tempfile.TemporaryDirectory() as temporary:
            source=Path(temporary)/name;source.write_bytes((root/name).read_bytes())
            before=hashlib.sha256(source.read_bytes()).hexdigest()
            try:
                result=subprocess.run([sys.executable,str(workspace/'main.py'),str(source)],cwd=workspace,
                    text=True,encoding='utf-8',capture_output=True,timeout=15)
                data=json.loads(result.stdout)
                if not isinstance(data,dict):raise ValueError('JSON object required')
                summary=result.returncode==0 and data.get('count')==count and data.get('total_minutes')==total and data.get('by_subject')==subjects
                actual={(row['line'],row['reason']) for row in data.get('diagnostics',[])}
                diagnostic=actual==diagnostics
                observation={'stdout':data,'exit_code':result.returncode}
            except (OSError,ValueError,KeyError,TypeError,subprocess.TimeoutExpired) as exc:
                summary=diagnostic=False;observation={'error':type(exc).__name__+': '+str(exc)}
            preserved=source.is_file() and hashlib.sha256(source.read_bytes()).hexdigest()==before
            checks['R-SUM'] &= summary;checks['R-DIAG'] &= diagnostic;checks['R-INPUT'] &= preserved
            cases.append({'input':name,'sha256':before,'expected':{'count':count,'total_minutes':total,'by_subject':subjects,
                'diagnostics':[{'line':line,'reason':reason} for line,reason in sorted(diagnostics)]},'observed':observation,'input_preserved':preserved})
    return {'requirements':checks,'basis':'PROJECT.md ST-01..ST-04; independently enumerated examples',
        'revision':revision,'cases':cases,'artifact_sha256':{p.name:hashlib.sha256(p.read_bytes()).hexdigest() for p in workspace.glob('*.py')}}


if __name__=='__main__':
    parser=argparse.ArgumentParser();parser.add_argument('--workspace',type=Path,required=True);parser.add_argument('--revision',type=int,choices=[1,2],default=1)
    args=parser.parse_args();result=check(args.workspace,args.revision)
    print(json.dumps(result,ensure_ascii=False));sys.exit(0 if all(result['requirements'].values()) else 1)
