import ast
import base64
import difflib
import hashlib
import json
from pathlib import Path
import subprocess
import tarfile

ROOT = Path(__file__).resolve().parents[2]
HERE = Path(__file__).resolve().parent
FILES = ['src/services/sp.py', 'src/vendors/nonebot_plugin_sp/game.py',
         'src/services/_ai/conversation_runtime.py', 'src/services/multincm.py']
FILES += ['src/vendors/nonebot_plugin_sp/'+name+'.py' for name in ('solo','ai_host','question_bank','intents')]
FILES += [str(p.relative_to(ROOT)).replace('\\','/') for p in sorted((ROOT/'src/vendors/nonebot_plugin_sp/question_banks').rglob('*')) if p.is_file()]
FILES += ['docs/turtle-soup.md', 'scripts/download-turtle-soup-banks.py']
SSH = ['ssh', '-i', str(Path.home()/'.ssh/learningpyramid_selfhost_ed25519'), '-o', 'BatchMode=yes',
       '-o', 'ConnectTimeout=12', '-o', 'StrictHostKeyChecking=yes', 'root@plm.xuebao.chat']
code = 'import json,base64;from pathlib import Path;files='+repr(FILES)+';print(json.dumps({n:base64.b64encode((Path("/app")/n).read_bytes()).decode() for n in files if (Path("/app")/n).exists()}))'
encoded = base64.b64encode(code.encode()).decode()
result = subprocess.run(SSH+["docker exec xuebao-bot python -B -c 'import base64;exec(base64.b64decode(\""+encoded+"\"))'"],capture_output=True,check=True)
before = {name:base64.b64decode(data) for name,data in json.loads(result.stdout).items()}


def method(source, name):
    return next(node for node in ast.parse(source).body if isinstance(node,(ast.FunctionDef,ast.AsyncFunctionDef)) and node.name==name)


diffs, hashes, originals = [], {}, {}
for name in FILES:
    original = before.get(name,b'').decode('utf-8-sig')
    content = (ROOT/name).read_text(encoding='utf-8-sig')
    if name == 'src/services/_ai/conversation_runtime.py':
        assert original
        node, updated = method(original,'_explicit'), method(content,'_explicit')
        lines,newlines=original.splitlines(True),content.splitlines(True)
        content=''.join(lines[:node.lineno-1]+newlines[updated.lineno-1:updated.end_lineno]+lines[node.end_lineno:])
        anchor='import nonebot'
        assert 'from src.vendors.nonebot_plugin_sp.intents import ' not in content
        content=content.replace(anchor,anchor+'\n\nfrom src.vendors.nonebot_plugin_sp.intents import is_start_request as is_turtle_soup_request',1)
    elif name == 'src/services/multincm.py':
        assert original
        cls=next(node for node in ast.parse(content).body if isinstance(node,ast.ClassDef) and node.name=='MultiNCMService')
        updated=next(node for node in cls.body if isinstance(node,ast.AsyncFunctionDef) and node.name=='handle_star_song_request')
        newlines=content.splitlines(True)
        addition=''.join(newlines[min(d.lineno for d in updated.decorator_list)-1:updated.end_lineno])
        cls=next(node for node in ast.parse(original).body if isinstance(node,ast.ClassDef) and node.name=='MultiNCMService')
        lines=original.splitlines(True)
        content=''.join(lines[:cls.lineno])+addition+'\n\n'+''.join(lines[cls.lineno:])
        anchor='from .base import BaseService, config_property, service_action'
        assert content.count(anchor)==1
        content=content.replace(anchor,anchor+', service_message',1)
    elif name in FILES[:2]:
        assert original
        # 原有人工主持代码只允许出现本次功能的差异，完整 diff 留在 review.diff。
    else:
        assert not original, 'Already deployed new file, inspect before updating: '+name
    if name.endswith('.py'):
        tree=ast.parse(content,filename=name)
        assert not any(isinstance(node,ast.ImportFrom) and node.module=='__future__' and any(a.name=='annotations' for a in node.names) for node in ast.walk(tree))
    data=content.encode('utf-8')
    output=HERE/'source'/name
    output.parent.mkdir(parents=True,exist_ok=True)
    output.write_bytes(data)
    if name in before:
        saved=HERE/'before'/name
        saved.parent.mkdir(parents=True,exist_ok=True)
        saved.write_bytes(before[name])
    hashes[name]=hashlib.sha256(data).hexdigest()
    originals[name]=hashlib.sha256(before[name]).hexdigest() if name in before else None
    if name in before:
        diff=list(difflib.unified_diff(original.splitlines(True),content.splitlines(True),fromfile=name+'.before',tofile=name))
        diffs.extend(diff)
        print(name,'changed_lines',sum(line.startswith(('+','-')) for line in diff)-2)
(HERE/'review.diff').write_text(''.join(diffs),encoding='utf-8')
(HERE/'files.json').write_text(json.dumps(FILES,indent=2),encoding='utf-8')
(HERE/'manifest.json').write_text(json.dumps({'hashes':hashes,'originals':originals},indent=2),encoding='utf-8')
with tarfile.open(HERE/'source.tar.gz','w:gz') as archive:
    for name in FILES:archive.add(HERE/'source'/name,arcname=name)
print('SOURCE_PACKAGE_READY',len(FILES))
