import json, sys, os, re
T='/tmp/claude-0/-home-user-ATM7039S/cd0977f9-5636-5c3a-8646-e7cd1368d085/tasks/'
out=sys.argv[1]
os.makedirs(out+'/answers',exist_ok=True); os.makedirs(out+'/traces',exist_ok=True)
summ={}
for line in open('/tmp/claude-0/s/249562531364/scratchpad/agentmap.txt'):
    run,aid=line.split()
    f=T+aid+'.output'
    if not os.path.exists(f): continue
    report=None; calls=[]
    for l in open(f):
        d=json.loads(l)
        m=d.get('message',{})
        if d.get('type')!='assistant': continue
        for b in m.get('content',[]) if isinstance(m.get('content'),list) else []:
            if b.get('type')=='tool_use':
                inp=b['input']
                if b['name']=='SubagentHandback':
                    report=inp.get('report') or inp.get('message') or json.dumps(inp)
                else:
                    calls.append({'tool':b['name'],'input':{k:(v if len(str(v))<400 else str(v)[:400]+'...') for k,v in inp.items()}})
    if report is None: continue
    open(f'{out}/answers/{run}.txt','w').write(report)
    s=json.dumps(calls)
    leak=[c for c in calls if 'kc-research' in re.sub(r'--exclude-dir=\S+','',json.dumps(c['input'])).replace('kc-research/prototypes/kq/cli.py','')]
    kq=[c for c in calls if 'kq/cli.py' in json.dumps(c['input'])]
    json.dump(calls,open(f'{out}/traces/{run}.json','w'),indent=1)
    summ[run]={'tool_calls':len(calls),'kq_calls':len(kq),'kc_research_access_other_than_cli':len(leak),'leak_detail':[json.dumps(c['input'])[:200] for c in leak]}
json.dump(summ,open(out+'/trace-summary.json','w'),indent=1)
print(json.dumps(summ,indent=1))
