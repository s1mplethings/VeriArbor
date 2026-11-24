"""Stage the explicitly authorized simulated user event; never edit product code.

The actual requirement commit is the normal Host CLI `revise` operation.
"""
import argparse
import hashlib
import json
from copy import deepcopy
from pathlib import Path


def main():
    from cgkn.state.acceptance import identity
    parser=argparse.ArgumentParser();parser.add_argument('--config',type=Path,required=True)
    parser.add_argument('--output',type=Path,required=True);args=parser.parse_args()
    config=json.loads(args.config.read_text(encoding='utf-8'))
    rd=Path(config['run_root'])/'store'/config['project_id']/config['run_id']
    # Resolve through the same frozen event chain used by the normal CLI.
    frozen=json.loads((rd/'goal-config.json').read_text(encoding='utf-8'))
    events=rd/'events.jsonl'
    for line in events.read_text(encoding='utf-8').splitlines() if events.exists() else []:
        event=json.loads(line)
        if event['event_type'] in {'GOAL_CONFIG_EXTENDED','GOAL_CONFIG_REVISED','GOAL_FRAMEWORK_REVISED'}:
            if event['data']['parent_identity']!=identity(frozen):raise ValueError('broken config lineage')
            frozen=json.loads((rd/'goal-config-revisions'/(event['data']['identity']+'.json')).read_text(encoding='utf-8'))
            if identity(frozen)!=event['data']['identity']:raise ValueError('changed config revision')
    if frozen['config']!=config:raise ValueError('use the current frozen config')
    workspace=Path(config['inputs_and_workspace']['workspace']);document=workspace/'story.md'
    if not (workspace/'main.py').is_file():raise ValueError('apply only after a partial product exists')
    reference=next(row for row in config['context_documents'] if row['path']=='story.md')
    raw=document.read_bytes()
    if hashlib.sha256(raw).hexdigest()!=reference['sha256']:raise ValueError('story source changed')
    text=raw.decode('utf-8')
    old='所有有效记录计入；重复记录在版本 1 中分别计入。'
    if old not in text:raise ValueError('version-1 story clause not found')
    text=text.replace(old,'同一天、同一科目、同一题目的重复记录，仅最后一条有效记录计入；其他有效记录计入。')
    text=text.replace('## ST-01 — 正确汇总，版本 1','## ST-01 — 正确汇总，版本 2')
    text=text.replace('## ST-02 — 可定位诊断，版本 1','## ST-02 — 可定位诊断，版本 2')
    text=text.replace('无效记录不得进入条数和总计。','无效记录不得进入条数和总计。被替代的有效记录保留行号及 `superseded` 诊断。')
    text+='\n修订来源：SIMULATED_USER_REVISION，revision-event.json；不是实际历史用户反馈。\n'
    revised=deepcopy(config)
    for key in ('R-SUM','R-DIAG'):revised['requirements'][key]['revision']='2'
    revised['requirement_revision']={'parent_config_identity':identity(frozen),'authority_reference':'SIMULATED_USER_REVISION:practice_summary/revision-event.json'}
    revised['completion']['checker_args']=['--revision','2']
    for row in revised['context_documents']:
        if row['path']=='story.md':row.update(revision='2',sha256=hashlib.sha256(text.encode()).hexdigest())
    if args.output.exists():raise ValueError('preserve existing staged revision')
    document.write_text(text,encoding='utf-8',newline='\n')
    args.output.write_text(json.dumps(revised,ensure_ascii=False,indent=2),encoding='utf-8')
    print(json.dumps({'status':'USER_EVENT_STAGED_NOT_COMMITTED','config':str(args.output),'provider_calls':0}))


if __name__=='__main__':main()
