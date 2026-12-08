import json,re,os,random,sys
c={x['id']:x for x in json.load(open('../../benchmark/cases.json'))['cases']}
res={}
for f in sorted(os.listdir('answers')):
    run=f[:-4]; cond,q=run.split('-'); t=open('answers/'+f).read()
    facts=c[q]['required_facts']
    hit=[fa['id'] for fa in facts if any(re.search(p,t,re.I) for p in fa['patterns'])]
    res[run]={'cond':cond,'case':q,'regex_facts':len(hit),'of':len(facts),'missed':[fa['id'] for fa in facts if fa['id'] not in hit]}
json.dump(res,open('regex-grades.json','w'),indent=1)
for k,v in res.items(): print(k,v['regex_facts'],'/',v['of'],v['missed'])
