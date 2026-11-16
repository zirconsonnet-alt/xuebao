import base64
import json
from pathlib import Path
import subprocess

SSH = ['ssh', '-i', str(Path.home()/'.ssh/learningpyramid_selfhost_ed25519'),
       '-o', 'BatchMode=yes', '-o', 'ConnectTimeout=12', '-o', 'StrictHostKeyChecking=yes', 'root@plm.xuebao.chat']
code = '''
from pathlib import Path
import json,sqlite3,hashlib
for name in ('src/services/sp.py','src/vendors/nonebot_plugin_sp/solo.py','src/services/_ai/conversation_runtime.py'):
 p=Path('/app')/name
 print('SOURCE',name,p.exists(),hashlib.sha256(p.read_bytes()).hexdigest() if p.exists() else None)
for path in Path('/app/data').rglob('*.db'):
 if '1034063784' not in str(path):continue
 conn=sqlite3.connect('file:'+str(path)+'?mode=ro',uri=True)
 tables=[r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")]
 print('GROUP_DB',str(path),'CONFIG_TABLES',[t for t in tables if 'service' in t])
 for table in tables:
  if table not in ('service_configs','service_state_entries'):continue
  cols=[r[1] for r in conn.execute('PRAGMA table_info('+table+')')]
  print('COLUMNS',table,cols)
  rows=conn.execute('SELECT * FROM '+table).fetchall()
  for row in rows:
   if any(str(v) in ('turtle_soup','turtle_soup_service') for v in row):print('TURTLE_CONFIG',row)
 conn.close()
'''
payload = base64.b64encode(code.encode()).decode()
command = "docker exec xuebao-bot python -B -c 'import base64;exec(base64.b64decode(\""+payload+"\"))'"
result = subprocess.run(SSH+[command], capture_output=True, check=True)
print(result.stdout.decode('utf-8',errors='replace'))
