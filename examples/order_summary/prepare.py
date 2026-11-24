"""Prepare one project-only workspace manifest; no product implementation or calls."""
import argparse,hashlib,json
from pathlib import Path

def sha(p):return hashlib.sha256(p.read_bytes()).hexdigest()
def configuration(destination):
    root=Path(__file__).resolve().parent;project=root/'project';control=root/'controller'
    rows={k:{'must':True,'description':v,'story_ref':s,'revision':'v1','source':{'path':s,'sha256':sha(project/s)},'unknowns':['Implementation and finite generalization unobserved']} for k,v,s in (
        ('ST-ORDERS','Satisfy current order and input-preservation contract','stories/ST-ORDERS.md'),
        ('ST-SHIPPING','Satisfy current shipping story','stories/ST-SHIPPING.md'),
        ('ST-DOC','Deliver reproducible usage and the current complete example','INTERFACE.md'))}
    rows['ST-ORDERS']['observable_conditions']={'actual_cli':True,'immutable_input':True,
        'finite_boundary_input':True,'reject_empty_input':True,'diagnostic_on_rejection':True,'preserve_output_on_rejection':True}
    rows['ST-SHIPPING']['observable_conditions']=['Independent per-order, totals, types and diagnostics validation of the actual invocation output']
    return {'project_id':'order-summary','run_id':'continuous-one','run_root':str(destination/'run'),
        'root_goal':'Deliver a reusable synthetic order CSV CLI following current stories and interface.',
        'requirements':rows,'project_document':'PROJECT.md',
        'inputs_and_workspace':{'workspace':str(destination/'product'),'inputs':[{'path':str(project/'inputs/orders.csv'),'name':'orders.csv','sha256':sha(project/'inputs/orders.csv')}]},
        'seed_artifacts':[{'source':str(p),'destination':p.relative_to(project).as_posix(),'sha256':sha(p),'provenance':'Current user project material only'} for p in project.rglob('*') if p.is_file() and 'inputs' not in p.relative_to(project).parts],
        'context_documents':[{'path':s,'roles':['agent','worker'],'required':True,'requirement_refs':[k],'sha256':row['source']['sha256'],'revision':'v1'} for k,row in rows.items() for s in [row['story_ref']]],
        'completion':{'checker_path':str(control/'root_checker.py'),'checker_sha256':sha(control/'root_checker.py'),'checker_sources':{str(control/'check_result.py'):sha(control/'check_result.py')},
            'checker_args':['--revision','v1','--baseline',str(control/'baselines/orders.csv'),'--baseline-sha256',sha(control/'baselines/orders.csv'),'--boundary',str(control/'baselines/boundary.csv'),'--boundary-sha256',sha(control/'baselines/boundary.csv')],
            'executions':[{'id':'orders-current','interface_id':'order-summary','contract_version':'1','requirement_refs':['ST-ORDERS','ST-SHIPPING','ST-DOC'],
                'input_path':'inputs/orders.csv','output_name':'summary.json','argv':['{input}','--output','{output}'],'expected_exit_codes':[0]},
                {'id':'orders-boundary','interface_id':'order-summary','contract_version':'1','requirement_refs':['ST-ORDERS','ST-SHIPPING'],
                    'input_path':'inputs/orders.csv','output_name':'boundary/summary.json','argv':['{input}','--output','{output}'],
                    'expected_exit_codes':[0],'input_content':(control/'baselines/boundary.csv').read_text(encoding='utf-8')},
                {'id':'orders-empty-input','interface_id':'order-summary','contract_version':'1','requirement_refs':['ST-ORDERS'],'input_path':'inputs/orders.csv','output_name':'summary.json',
                    'argv':['{input}','--output','{output}'],'expected_exit_codes':list(range(1,256)),
                    'input_content':(control/'baselines/orders.csv').read_text(encoding='utf-8').splitlines()[0]+'\n'}],
            'requirements_argument':'--requirements-json','description':'Independent current order, input and documentation observations','valid_exit_codes':[0],'timeout_seconds':30},
        'resource_and_effect_limits':{'authorization_reference':None,'billing_mode':'api_estimated_with_frozen_upper_rates','currency':None,'pricing_reference':None,
            'max_api_calls':20,'max_input_tokens':200000,'max_output_tokens':30000,'max_estimated_cost':None,'input_cost_per_million':None,'output_cost_per_million':None,
            'max_seconds':1200,'max_planning_decisions':8,'max_calls_per_leaf':4,'max_parallel':2,'allowed_egress':['explicit authorized Provider only'],
            'models':{'planner':{'model':'qwen','model_id':None},'worker':{'model':'qwen','model_id':None}}}}
if __name__=='__main__':
    p=argparse.ArgumentParser();p.add_argument('--destination',type=Path,required=True);a=p.parse_args()
    dest=a.destination.resolve();dest.mkdir(parents=True,exist_ok=True)
    with (dest/'config.json').open('x',encoding='utf-8') as f:json.dump(configuration(dest),f,ensure_ascii=False,indent=2)
    print(json.dumps({'status':'PREPARED_NOT_EXECUTED','config':str(dest/'config.json'),'provider_calls':0}))
