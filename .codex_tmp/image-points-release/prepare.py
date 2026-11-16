import ast
import base64
import difflib
import json
from pathlib import Path
import subprocess
import tarfile

ROOT = Path(__file__).resolve().parents[2]
HERE = Path(__file__).resolve().parent
FILES = [
    'src/support/points.py', 'src/support/db.py', 'src/support/core.py',
    'src/services/_vision/commands.py', 'src/services/_vision/tools.py',
    'src/services/_ai/tool_execution.py', 'src/services/_ai/tool_backends.py',
    'src/services/_ai/api_runtime.py',
    'src/support/interaction_cleanup.py', 'src/support/group.py',
    'src/services/menu_navigation.py', 'src/services/settings_navigation.py',
    'src/services/base.py', 'src/vendors/nonebot_plugin_multincm/interaction/commands/search.py',
]
ssh = ['ssh', '-i', str(Path.home()/'.ssh/learningpyramid_selfhost_ed25519'), '-o', 'BatchMode=yes', '-o', 'ConnectTimeout=12', '-o', 'StrictHostKeyChecking=yes', 'root@plm.xuebao.chat']
remote = "import base64,json; from pathlib import Path; root=Path('/home/bylou/xuebao'); files=" + repr(FILES) + "; print(json.dumps({p:base64.b64encode((root/p).read_bytes()).decode() for p in files if (root/p).exists()}))"
result = subprocess.run(ssh+['python3 -'], input=remote.encode(), capture_output=True, check=True)
before = {p: base64.b64decode(v).decode('utf-8') for p, v in json.loads(result.stdout).items()}

def method(source, name):
    matches = [node for node in ast.walk(ast.parse(source)) if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)) and node.name == name]
    assert len(matches) == 1, (name, len(matches))
    node = matches[0]
    return ''.join(source.splitlines(keepends=True)[node.lineno-1:node.end_lineno]) + '\n'

def replace_method(source, name, replacement):
    old = method(source, name)
    assert source.count(old) == 1, name
    return source.replace(old, replacement, 1)

def class_method(source, class_name, name):
    cls = next(node for node in ast.parse(source).body if isinstance(node, ast.ClassDef) and node.name == class_name)
    node = next(node for node in cls.body if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)) and node.name == name)
    return ''.join(source.splitlines(keepends=True)[node.lineno-1:node.end_lineno]) + '\n'

diffs = []
for filename in FILES:
    local = (ROOT/filename).read_text(encoding='utf-8')
    original = before.get(filename, '')
    if filename == 'src/support/db.py':
        content = original.replace('    def reserve_sign_in(', method(local, 'get_points_refund') + '\n' + method(local, 'refund_points_cost') + '\n    def reserve_sign_in(', 1)
    elif filename == 'src/support/core.py':
        content = original
        for name in ('_check_points_cost', 'execute_tool'):
            content = replace_method(content, name, method(local, name))
        content = content.replace('    async def execute_tool(', method(local, '_refund_failed_tool_cost') + '\n    async def execute_tool(', 1)
        if 'import asyncio\n' not in content:
            content = content.replace('import ', 'import asyncio\nimport ', 1)
    elif filename == 'src/support/group.py':
        content = replace_method(original, 'run_flow', method(local, 'run_flow'))
        for cls, name in (('NoneBotGroupGateway', 'send_msg'), ('NoneBotGroupGateway', 'delete_msg'), ('Group', 'send_msg')):
            old = class_method(content, cls, name)
            assert content.count(old) == 1
            content = content.replace(old, class_method(local, cls, name), 1)
    elif filename == 'src/services/_ai/api_runtime.py':
        content = original
        for old, new in (
            ('return None, f"DeepSeek 官方兜底调用失败：{exc}"', 'return None, "对话服务暂时不可用，请稍后再试。"'),
            ('return f"出错了：{exc}"', 'return "这次回复没能完成，请稍后再试。"'),
            ('return f"所有模型都不可用，请稍后再试：{last_error}"', 'return "对话服务暂时不可用，请稍后再试。"'),
        ):
            assert content.count(old) == 1
            content = content.replace(old, new, 1)
        start = content.index('                err_text = (', content.index('            except AuthenticationError as exc:', content.index('    async def call_api(')))
        end = content.index('                print(f"[API]', start)
        content = content[:start] + '                err_text = "对话服务鉴权失败，请联系管理员检查配置。"\n' + content[end:]
    else:
        content = local
    ast.parse(content)
    assert 'from __future__ import annotations' not in content, filename
    output = HERE/'source'/filename
    output.parent.mkdir(parents=True, exist_ok=True)
    output.write_text(content, encoding='utf-8', newline='\n')
    previous = HERE/'before'/filename
    previous.parent.mkdir(parents=True, exist_ok=True)
    previous.write_text(original, encoding='utf-8', newline='\n')
    diff = list(difflib.unified_diff(original.splitlines(True), content.splitlines(True), fromfile=filename+'.before', tofile=filename))
    diffs.extend(diff)
    print(filename, 'changed_lines', sum(line.startswith(('+','-')) for line in diff)-2)
(HERE/'review.diff').write_text(''.join(diffs), encoding='utf-8')
with tarfile.open(HERE/'source.tar.gz', 'w:gz') as archive:
    for filename in FILES:
        archive.add(HERE/'source'/filename, arcname=filename)
(HERE/'files.json').write_text(json.dumps(FILES, indent=2), encoding='utf-8')
