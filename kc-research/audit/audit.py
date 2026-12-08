#!/usr/bin/env python3
"""Repository information audit for ATM7039S (read-only).
Usage: python kc-research/audit/audit.py [--repo .] --out kc-research/audit/audit.json"""
import argparse, json, re, subprocess, collections, os, posixpath
from pathlib import Path

CLASSES = [  # first match wins
 ('agent-instructions', r'^(AGENTS|CLAUDE)\.md$|(^|/)AGENTS\.md$'),
 ('ci', r'^\.github/'),
 ('register-canonical', r'^registers/(canonical|schemas|curated)/'),
 ('register-generated', r'^registers/generated/'),
 ('ledger-findings', r'^evidence/(findings|contradictions)\.(json|md)$'),
 ('ledger-observations', r'^evidence/observations(\.json|/OBS-\d+.*)$'),
 ('ledger-predictions', r'^evidence/predictions\.json$'),
 ('ledger-catalogue', r'^evidence/(sources|files|artifacts|catalogue)\.(json|md)$'),
 ('schemas', r'/schemas?/|\.schema\.json$'),
 ('evidence-firmware-derived', r'^evidence/firmware/'),
 ('evidence-hardware-derived', r'^evidence/hardware/'),
 ('evidence-linux', r'^evidence/(linux|build)/'),
 ('evidence-other', r'^evidence/|^comparisons/'),
 ('specification', r'^specifications/'),
 ('physical-record', r'^baremetal/physical/|^research/adb/evidence/|physical-validation-record'),
 ('physical-test-guide', r'PHYSICAL-TEST-GUIDE|V3-STEP-BY-STEP|approval-request'),
 ('computational-research', r'^research/adb/computational/'),
 ('research-narrative', r'^research/'),
 ('report-historical', r'^reports/'),
 ('docs-reference', r'^docs/'),
 ('tests', r'^tests/|/tests/'),
 ('build-infra', r'(Makefile|\.ld|\.cmd|\.sh|requirements-.*\.txt|\.gitattributes|\.gitignore|lean-toolchain)$'),
 ('implementation-source', r'\.(c|h|S|dts|dtsi|config|lean)$|^linux/|^baremetal/|^device/'),
 ('tooling-python', r'\.py$'),
 ('readme', r'README\.md$'),
 ('other', r'.'),
]
ID_PATTERNS = {
 'finding': r'\b(?:ID|DT|BOOT|MEM|FW|GPU|KERN|STOR|CPU|GPIO|CLK|UART|USB|PWR|DOC|MAP|IRQ|DISP|LIC|INPUT|LNX|FAM|UI|REG|ARCH)-\d{3}\b',
 'observation': r'\bOBS-\d{3}\b',
 'contradiction': r'\bC-[A-Z0-9-]+\b',
 'prediction': r'\bP-?\d{2,3}\b|\bPRED-\d+\b',
 'safety': r'\bSR-\d{3}\b',
 'pr': r'PR #\d+',
}
def toks(n): return n//4

def main():
    ap=argparse.ArgumentParser(); ap.add_argument('--repo',default='.'); ap.add_argument('--out')
    a=ap.parse_args(); root=Path(a.repo).resolve()
    files=subprocess.run(['git','-C',str(root),'ls-files'],capture_output=True,text=True,check=True).stdout.split('\n')
    files=[f for f in files if f]
    head=subprocess.run(['git','-C',str(root),'rev-parse','HEAD'],capture_output=True,text=True).stdout.strip()
    rows=[]; byclass=collections.defaultdict(lambda:[0,0])
    idrefs=collections.defaultdict(lambda:collections.defaultdict(set))
    links=[]; broken=[]
    for f in files:
        p=root/f
        try: size=p.stat().st_size
        except FileNotFoundError: continue
        cls=next(c for c,rx in CLASSES if re.search(rx,f))
        byclass[cls][0]+=1; byclass[cls][1]+=size
        rows.append(dict(path=f,cls=cls,bytes=size,est_tokens=toks(size)))
        if size>3_000_000 or not re.search(r'\.(md|json|py|c|h|txt|dts|S|sh|cmd)$',f): continue
        try: text=p.read_text(encoding='utf-8')
        except Exception: continue
        for kind,rx in ID_PATTERNS.items():
            for m in set(re.findall(rx,text)): idrefs[kind][m].add(f)
        if f.endswith('.md'):
            for m in re.finditer(r'\]\(([^)\s]+)\)',text):
                t=m.group(1)
                if re.match(r'^(https?:|mailto:|#)',t): continue
                tp=t.split('#')[0]
                if not tp: continue
                target=posixpath.normpath(posixpath.join(posixpath.dirname(f),tp))
                links.append((f,target))
                if not (root/target).exists(): broken.append(dict(src=f,target=t))
    # ledger coverage
    F=json.loads((root/'evidence/findings.json').read_text())
    fids={x['id'] for x in F}
    O=json.loads((root/'evidence/observations.json').read_text())
    obs_ledger={o['id'] for o in O}
    obs_mentioned=set(idrefs['observation'])
    finding_refs={k:len(v) for k,v in idrefs['finding'].items()}
    unknown_finding_like=sorted(k for k in idrefs['finding'] if k not in fids)
    never_cited=sorted(i for i in fids if finding_refs.get(i,0)<=2)  # only findings.json/md
    md_total=sum(r['bytes'] for r in rows if r['path'].endswith('.md'))
    out=dict(revision=head,files=len(rows),total_bytes=sum(r['bytes'] for r in rows),
      est_tokens_total=toks(sum(r['bytes'] for r in rows)), est_tokens_markdown=toks(md_total),
      by_class={k:dict(files=v[0],bytes=v[1],est_tokens=toks(v[1])) for k,v in sorted(byclass.items(),key=lambda kv:-kv[1][1])},
      largest=sorted(rows,key=lambda r:-r['bytes'])[:15],
      ledger=dict(findings=len(F),observations_in_ledger=sorted(obs_ledger),observations_mentioned=sorted(obs_mentioned),
        observations_missing_from_ledger=sorted(obs_mentioned-obs_ledger),
        finding_like_ids_not_in_ledger=unknown_finding_like[:60],
        findings_cited_only_by_ledger=len(never_cited)),
      id_reference_fanout={k:dict(distinct_ids=len(v),files_with_refs=len(set().union(*v.values())) if v else 0) for k,v in idrefs.items()},
      obs_fanout={k:sorted(v) for k,v in sorted(idrefs['observation'].items())},
      markdown_links=len(links), broken_links=broken)
    js=json.dumps(out,indent=1,default=list)
    if a.out: Path(a.out).write_text(js)
    print(json.dumps({k:out[k] for k in ['revision','files','total_bytes','est_tokens_total','est_tokens_markdown','by_class','ledger','id_reference_fanout','markdown_links']},indent=1,default=list))
    print('broken links:',len(broken)); [print(' ',b) for b in broken[:25]]
main()
