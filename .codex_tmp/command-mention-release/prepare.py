import ast
import base64
import difflib
import hashlib
import json
from pathlib import Path
import subprocess
import tarfile

ROOT=Path(__file__).resolve().parents[2]
HERE=Path(__file__).resolve().parent
FILES=['bot.py','src/app.py','src/services/_ai/conversation_runtime.py','src/services/multincm.py','src/services/_ai/command_history.py']
SSH=['ssh','-i',str(Path.home()/'.ssh/learningpyramid_selfhost_ed25519'),'-o','BatchMode=yes','-o','ConnectTimeout=12','-o','StrictHostKeyChecking=yes','root@plm.xuebao.chat']
code='import json,base64;from pathlib import Path;files='+repr(FILES)+';print(json.dumps({n:base64.b64encode((Path("/app")/n).read_bytes()).decode() for n in files if (Path("/app")/n).exists()}))'
encoded=base64.b64encode(code.encode()).decode()
result=subprocess.run(SSH+["docker exec xuebao-bot python -B -c 'import base64;exec(base64.b64decode(\""+encoded+"\"))'"],capture_output=True,check=True)
before={n:base64.b64decode(v) for n,v in json.loads(result.stdout).items()}


def function(source,name):
    return next(node for node in ast.parse(source).body if isinstance(node,(ast.FunctionDef,ast.AsyncFunctionDef)) and node.name==name)


hashes,originals,diffs={},{},[]
for name in FILES:
    original=before.get(name,b'').decode('utf-8-sig')
    local=(ROOT/name).read_text(encoding='utf-8-sig')
    content=original
    if name=='bot.py':
        anchor='driver = nonebot.get_driver()'
        assert content.count(anchor)==1 and 'driver.config.command_start =' not in content
        content=content.replace(anchor,anchor+'\ndriver.config.command_start = set(driver.config.command_start) | {"*", "/"}',1)
    elif name=='src/app.py':
        anchor='register_all_service_handlers()'
        assert content.count(anchor)==1 and 'command_history import' not in content
        content=content.replace(anchor,anchor+'\nfrom src.services._ai.command_history import register_command_history\nregister_command_history()',1)
    elif name=='src/services/_ai/conversation_runtime.py':
        for target in ('_is_command','_explicit','handle_group_message'):
            old,new=function(content,target),function(local,target)
            lines,updated=content.splitlines(True),local.splitlines(True)
            content=''.join(lines[:old.lineno-1]+updated[new.lineno-1:new.end_lineno]+lines[old.end_lineno:])
        addition=[]
        for target in ('_mentions_name','_addressed_to_bot'):
            assert not any(isinstance(node,(ast.FunctionDef,ast.AsyncFunctionDef)) and node.name==target for node in ast.parse(content).body)
            node=function(local,target)
            addition.append(''.join(local.splitlines(True)[node.lineno-1:node.end_lineno]))
        anchor='async def _judge_and_reply'
        assert content.count(anchor)==1
        content=content.replace(anchor,'\n\n'.join(addition)+'\n\n\n'+anchor,1)
    elif name=='src/services/multincm.py':
        cls=next(n for n in ast.parse(content).body if isinstance(n,ast.ClassDef) and n.name=='MultiNCMService')
        node=next(n for n in cls.body if isinstance(n,ast.AsyncFunctionDef) and n.name=='handle_star_song_request')
        lines=content.splitlines(True)
        content=''.join(lines[:min(d.lineno for d in node.decorator_list)-1]+lines[node.end_lineno:])
        content=content.replace('from .base import BaseService, config_property, service_action, service_message','from .base import BaseService, config_property, service_action',1)
    else:
        assert not original
        content=local
    tree=ast.parse(content,filename=name)
    assert not any(isinstance(node,ast.ImportFrom) and node.module=='__future__' and any(a.name=='annotations' for a in node.names) for node in ast.walk(tree))
    output=HERE/'source'/name
    output.parent.mkdir(parents=True,exist_ok=True)
    output.write_text(content,encoding='utf-8',newline='\n')
    hashes[name]=hashlib.sha256(output.read_bytes()).hexdigest()
    originals[name]=hashlib.sha256(before[name]).hexdigest() if name in before else None
    if name in before:
        saved=HERE/'before'/name
        saved.parent.mkdir(parents=True,exist_ok=True)
        saved.write_bytes(before[name])
        diff=list(difflib.unified_diff(original.splitlines(True),content.splitlines(True),fromfile=name+'.before',tofile=name))
        diffs.extend(diff)
        print(name,'changed_lines',sum(line.startswith(('+','-')) for line in diff)-2)
(HERE/'review.diff').write_text(''.join(diffs),encoding='utf-8')
(HERE/'files.json').write_text(json.dumps(FILES,indent=2),encoding='utf-8')
(HERE/'manifest.json').write_text(json.dumps({'hashes':hashes,'originals':originals},indent=2),encoding='utf-8')
with tarfile.open(HERE/'source.tar.gz','w:gz') as archive:
    for name in FILES:archive.add(HERE/'source'/name,arcname=name)
print('PACKAGE_READY',len(FILES))
