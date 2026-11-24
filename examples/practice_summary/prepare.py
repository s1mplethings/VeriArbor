"""Prepare exactly one ordinary goal-driven run. No Provider calls or product code."""
import argparse
import hashlib
import json
from pathlib import Path


def sha(path):return hashlib.sha256(path.read_bytes()).hexdigest()


def configuration(destination):
    here=Path(__file__).resolve().parent
    return {
        'project_id':'practice-summary','run_id':'continuous-one',
        'root_goal':'Deliver a reusable practice CSV summary CLI with independently checkable outcomes and retained inputs.',
        'run_root':str(destination/'run'),'requirements':{
            key:{'must':True,'description':description,'story_ref':'story.md#'+story,'revision':'1',
                 'source':{'path':'story.md','sha256':sha(here/'PROJECT.md')}}
            for key,description,story in [
                ('R-SUM','Satisfy the applicable ST-01 summary behavior in story.md','ST-01'),
                ('R-DIAG','Satisfy the applicable ST-02 diagnostic behavior in story.md','ST-02'),
                ('R-INPUT','Reusable invocation and byte-preserved input under ST-03','ST-03'),
                ('R-DOC','Deliver the handoff documents and example under ST-04','ST-04')]},
        'inputs_and_workspace':{'workspace':str(destination/'product'),'inputs':[
            {'path':str(here/name),'name':name,'sha256':sha(here/name)} for name in ('records.csv','boundary.csv')]},
        'seed_artifacts':[{'source':str(here/source),'destination':target,'sha256':sha(here/source),
            'provenance':'User-supplied project context; not a generated capability or verified output'}
            for source,target in [('PROJECT.md','story.md'),('growth.json','growth.json')]],
        'project_document':'story.md','growth_constraints':'growth.json',
        'context_documents':[{'path':'story.md','roles':['worker'],'requirement_refs':['R-SUM','R-DIAG','R-INPUT','R-DOC'],
            'required':True,'sha256':sha(here/'PROJECT.md'),'revision':'1','file_purpose':'Canonical user stories and UNKNOWNs'}],
        'completion':{'checker_path':str(here/'checker.py'),'checker_sha256':sha(here/'checker.py'),
            'checker_args':['--revision','1'],'valid_exit_codes':[0,1],'timeout_seconds':60,
            'description':'Independent story-based CLI output, diagnostic, input-preservation and documentation checks',
            'public_acceptance_interface':{'command':'python main.py <csv-path>','output':'JSON count,total_minutes,by_subject,diagnostics[{line,reason}]'}},
        'resource_and_effect_limits':{
            'authorization_reference':None,'billing_mode':'api_estimated_with_frozen_upper_rates',
            'currency':None,'pricing_reference':None,'max_api_calls':20,'max_input_tokens':200000,'max_output_tokens':30000,
            'max_estimated_cost':None,'input_cost_per_million':None,'output_cost_per_million':None,
            'max_seconds':1200,'max_planning_decisions':8,'max_calls_per_leaf':4,'max_parallel':2,
            'allowed_egress':['sanitized synthetic inputs and admitted project context to explicitly authorized Provider'],
            'models':{'planner':{'model':'qwen','model_id':None},'worker':{'model':'qwen','model_id':None}}}}


if __name__=='__main__':
    parser=argparse.ArgumentParser();parser.add_argument('--destination',type=Path,required=True)
    parser.add_argument('--authorization',type=Path,help='Explicit task-specific limits and model routes; never credentials')
    args=parser.parse_args();destination=args.destination.resolve();destination.mkdir(parents=True,exist_ok=True)
    config=configuration(destination)
    if args.authorization:
        override=json.loads(args.authorization.read_text(encoding='utf-8'))
        if set(override)-set(config['resource_and_effect_limits']):raise ValueError('unknown authorization field')
        config['resource_and_effect_limits'].update(override)
    path=destination/'config.json'
    if path.exists():raise ValueError('preserve existing configuration; choose unused preparation directory')
    path.write_text(json.dumps(config,ensure_ascii=False,indent=2),encoding='utf-8')
    print(json.dumps({'config':str(path),'provider_calls':0,'status':'PREPARED_NOT_EXECUTED'}))
