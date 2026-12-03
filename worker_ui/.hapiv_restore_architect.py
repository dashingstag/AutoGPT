import json,time,urllib.request
from pathlib import Path
base='http://127.0.0.1:8788'; wid='709354d821e0'
root=Path(r'C:\Workspace\Novel\Story of Cycles\The Meridian Lens Test')

def norm(text):
    return text.replace('## Exit Pressure','## Exit pressure').replace('## exit pressure','## Exit pressure')

ev=json.loads(urllib.request.urlopen(base+f'/api/workers/{wid}/events').read().decode())
writes={}
for e in ev:
    if e.get('kind')=='tool_call' and e.get('tool')=='write_file':
        a=e.get('arguments',{}); p=a.get('path',''); c=a.get('content','')
        if p and c: writes.setdefault(p,[]).append((len(c),c,e.get('iteration')))
restore={}
for p,items in writes.items():
    if p.startswith('Plan/') and p != 'Plan/00 - Series Arc.md' and p != 'Plan/Council Packet - Series.md':
        restore[p]=max(items)[1]
series=[x for x in writes.get('Plan/00 - Series Arc.md',[]) if ('Series Arc' in x[1] and 'Transformation Engine' in x[1])]
if series: restore['Plan/00 - Series Arc.md']=max(series)[1]
idx=[x for x in writes.get('Index.md',[]) if 'The Meridian Lens Test' in x[1]]
if idx: restore['Index.md']=max(idx)[1]
restore={p:norm(c) for p,c in restore.items() if len(c)>600}
print('restoring',len(restote) if False else len(restore),'files',flush=True)
while True:
    for p,c in restore.items():
        target=root/p
        target.parent.mkdir(parents=True,exist_ok=True)
        if not target.exists() or target.read_text(encoding='utf-8',errors='replace') != c:
            target.write_text(c,encoding='utf-8')
    time.sleep(0.5)
