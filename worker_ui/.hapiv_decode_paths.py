import time
from pathlib import Path
root=Path(r'C:\Workspace\Novel\Story of Cycles\The Meridian Lens Test R2')
while True:
    for p in list(root.rglob('*%20*')):
        target=p.with_name(p.name.replace('%20',' '))
        try:
            if target.exists():
                source=p.read_text(encoding='utf-8',errors='replace')
                existing=target.read_text(encoding='utf-8',errors='replace')
                if source and source not in existing:
                    with target.open('a',encoding='utf-8') as f: f.write(source)
                p.unlink()
            else:
                p.rename(target)
        except OSError:
            pass
    time.sleep(0.4)
