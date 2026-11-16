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
    'src/app.py', 'src/services/base.py', 'src/services/registry.py',
    'src/services/ai.py', 'src/services/feature_catalog.py', 'src/services/feature_navigation.py',
    'src/services/menu_navigation.py', 'src/services/settings_navigation.py', 'src/services/settings_feature_navigation.py',
    'src/services/tarot.py', 'src/services/emojimix.py', 'src/services/multincm.py',
    'src/services/_vision/tools.py', 'src/support/core.py', 'src/support/group.py', 'src/support/tool_delivery.py',
    'src/services/_ai/ai_service_handlers.py', 'src/services/_ai/ai_control_actions.py',
    'src/services/_ai/ai_service_actions.py', 'src/services/_ai/ai_character_actions.py',
    'src/services/_ai/conversation_state.py', 'src/services/_ai/conversation_runtime.py',
    'src/services/_ai/message_references.py',
    'src/services/_ai/model_requests.py', 'src/services/_ai/api_runtime.py',
    'src/services/_ai/dialog_runtime.py', 'src/services/_ai/group_reply.py', 'src/services/_ai/group_state.py',
    'src/services/_ai/tool_execution.py', 'src/services/_ai/tool_backends.py',
    'src/services/_ai/tool_runtime.py', 'src/services/_ai/tool_schema.py',
    'src/services/_vision/commands.py', 'src/services/_vision/image_generation_api.py', 'src/services/_vision/image_jobs.py',
    'src/vendorlibs/command_handler/__init__.py', 'src/vendorlibs/cardmaker/html_card.py',
    'src/vendorlibs/cardmaker/resources.py', 'src/vendorlibs/cardmaker/templates/service_tree.html',
]
ssh = ['ssh', '-i', str(Path.home()/'.ssh/learningpyramid_selfhost_ed25519'), '-o', 'BatchMode=yes', '-o', 'ConnectTimeout=12', '-o', 'StrictHostKeyChecking=yes', 'root@plm.xuebao.chat']
remote = "import base64,json; from pathlib import Path; root=Path('/home/bylou/xuebao'); files=" + repr(FILES) + "; print(json.dumps({p:base64.b64encode((root/p).read_bytes()).decode() for p in files if (root/p).exists()}))"
result = subprocess.run(ssh+['python3 -'], input=remote.encode(), capture_output=True, check=True)
before = {p: base64.b64decode(v).decode('utf-8') for p, v in json.loads(result.stdout).items()}

def extract(source, name, cls=None, decorators=False):
    tree = ast.parse(source)
    nodes = tree.body if cls is None else next(n.body for n in tree.body if isinstance(n, ast.ClassDef) and n.name == cls)
    node = next(n for n in nodes if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef)) and n.name == name)
    start = min([node.lineno] + [d.lineno for d in node.decorator_list]) if decorators else node.lineno
    return ''.join(source.splitlines(keepends=True)[start-1:node.end_lineno]) + '\n'

def replace_func(source, local, name, cls=None):
    tree = ast.parse(source)
    nodes = tree.body if cls is None else next(n.body for n in tree.body if isinstance(n, ast.ClassDef) and n.name == cls)
    matches = [n for n in nodes if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef)) and n.name == name]
    assert len(matches) == 1
    node = matches[0]
    lines = source.splitlines(keepends=True)
    return ''.join(lines[:node.lineno-1]) + extract(local, name, cls) + ''.join(lines[node.end_lineno:])

def once(source, old, new):
    assert source.count(old) == 1, (old[:90], source.count(old))
    return source.replace(old, new, 1)

diffs = []
for filename in FILES:
    local = (ROOT/filename).read_text(encoding='utf-8')
    # 另一聊天正在编辑引用增强；本轮沿用已验证候选，避免覆盖或夹带其未完成改动。
    if filename in {'src/services/_ai/conversation_state.py', 'src/services/_ai/group_reply.py',
                    'src/services/_ai/dialog_runtime.py', 'src/services/_ai/conversation_runtime.py'}:
        frozen = (HERE/'validated_snapshot'/filename).read_text(encoding='utf-8')
        if filename.endswith('conversation_runtime.py'):
            start = frozen.index("                    service_config['_image_jobs'] = [")
            end = frozen.index("                    if text == ", start)
            new_start = local.index('                    image_jobs = sorted([')
            new_end = local.index('                    if text == ', new_start)
            frozen = frozen[:start] + local[new_start:new_end] + frozen[end:]
        local = frozen
    original = before.get(filename, '')
    if filename == 'src/support/core.py':
        content = original
        for name in ('check_permission', 'execute_tool'):
            content = replace_func(content, local, name, 'ToolRegistry')
        content = replace_func(content, local, '_execute_ai_tool_method', 'ServiceBridge')
    elif filename == 'src/support/group.py':
        content = replace_func(original, local, 'send_msg', 'NoneBotGroupGateway')
    elif filename == 'src/app.py':
        content = original
        for name in ('handle_menu', 'handle_settings'):
            content = replace_func(content, local, name)
        content = once(content, 'register_law_doc_tools()', 'register_law_doc_tools()\nfrom src.services.feature_catalog import register_menu_tool\nregister_menu_tool()')
        block = local[local.index('def _is_feature_question('):local.index('menu_entry = on_command(')]
        content = once(content, 'menu_entry = on_command("服务", aliases={"菜单"}, priority=2, block=True)', block + 'menu_entry = on_command("功能菜单", aliases={"菜单", "服务"}, priority=2, block=True)')
        content = once(content, 'settings_entry = on_command("设置", priority=2, block=True)', 'settings_entry = on_command("机器人设置", aliases={"设置"}, priority=2, block=True)')
        hook = '\n\n'.join(extract(local, name, decorators=True) for name in ('restore_background_image_jobs', 'stop_background_image_jobs'))
        content += '\n\n' + hook
    elif filename == 'src/services/_ai/api_runtime.py':
        content = original
        content = once(content, 'from .message_history import sanitize_tool_history', 'from .message_history import sanitize_tool_history\nfrom .model_requests import create_completion, current_model_run, ModelBudgetExceeded, ModelRun')
        start = local.index('        run = current_model_run()', local.index('    def _build_request_messages('))
        end = local.index('        if pending_media_message:', start)
        content = once(content, '        prefix_messages = [runtime_message]\n', '        prefix_messages = [runtime_message]\n' + local[start:end])
        start = local.index('        if not tools_enable:\n            from src.support.core import tool_registry', local.index('    async def _call_model_once('))
        end = local.index('        client = client or self._get_client_for_model(model)', start)
        content = once(content, '        client = client or self._get_client_for_model(model)', local[start:end] + '        client = client or self._get_client_for_model(model)')
        assert content.count('response = client.chat.completions.create(**request_params)') == 2
        content = content.replace('response = client.chat.completions.create(**request_params)', 'response = await create_completion(client, **request_params)')
        content = once(content, 'if message.tool_calls and self.tools_enable:', "if message.tool_calls and (tools_enable or all(call.function.name == 'show_feature_menu' for call in message.tool_calls)):")
        content = once(content, 'if tool_calls_data and self.tools_enable:', "if tool_calls_data and (tools_enable or all(item['function_name'] == 'show_feature_menu' for item in tool_calls_data.values())):")
        content = once(content, '            except Exception as exc:\n                traceback.print_exc()\n                return "这次回复没能完成，请稍后再试。"', '            except Exception as exc:\n                if isinstance(exc, ModelBudgetExceeded):\n                    return ""\n                traceback.print_exc()\n                return "这次回复没能完成，请稍后再试。"')
    else:
        content = local
    if filename == 'src/services/_ai/dialog_runtime.py' and original.count('\r\n') > original.count('\n') * 0.9:
        content = content.replace('\r\n', '\n').replace('\n', '\r\n')
    if filename.endswith('.py'):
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
    print(filename, 'changed_lines', max(0, sum(line.startswith(('+','-')) for line in diff)-2))
(HERE/'review.diff').write_text(''.join(diffs), encoding='utf-8')
with tarfile.open(HERE/'source.tar.gz', 'w:gz') as archive:
    for filename in FILES:
        archive.add(HERE/'source'/filename, arcname=filename)
(HERE/'files.json').write_text(json.dumps(FILES, indent=2), encoding='utf-8')
