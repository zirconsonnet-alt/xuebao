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
FILES = [
    'src/services/_ai/message_references.py',
    'src/services/_ai/group_reply.py',
    'src/services/_ai/conversation_runtime.py',
    'src/services/_ai/conversation_state.py',
    'src/services/_ai/dialog_runtime.py',
]
ssh = ['ssh', '-i', str(Path.home()/'.ssh/learningpyramid_selfhost_ed25519'), '-o', 'BatchMode=yes', '-o', 'ConnectTimeout=12', '-o', 'StrictHostKeyChecking=yes', 'root@plm.xuebao.chat']
code = "import json,base64;from pathlib import Path;files=" + repr(FILES) + ";print(json.dumps({name:base64.b64encode((Path('/app')/name).read_bytes()).decode() for name in files if (Path('/app')/name).exists()}))"
payload = base64.b64encode(code.encode()).decode()
remote = "docker exec xuebao-bot python -B -c 'import base64;exec(base64.b64decode(\"" + payload + "\"))'"
result = subprocess.run(ssh+[remote], capture_output=True, check=True)
before = {name: base64.b64decode(value) for name, value in json.loads(result.stdout).items()}


def method(source, name, cls=None):
    tree = ast.parse(source)
    nodes = tree.body if cls is None else next(node.body for node in tree.body if isinstance(node, ast.ClassDef) and node.name == cls)
    return next(node for node in nodes if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)) and node.name == name)


def replace(source, local, name, cls=None):
    original, updated = method(source, name, cls), method(local, name, cls)
    lines, new_lines = source.splitlines(True), local.splitlines(True)
    return ''.join(lines[:original.lineno-1] + new_lines[updated.lineno-1:updated.end_lineno] + lines[original.end_lineno:])


patches = {
    FILES[1]: ('GroupReplyMixin', ['_build_media_refs_from_message', '_build_tool_context', '_build_user_message', 'reply', 'reply_with_zhihu'], 'from .message_references import event_reply_reference, is_image_question, prepare_reference_context, reply_message_id'),
    FILES[2]: (None, ['_explicit', 'handle_group_message'], 'from .message_references import event_reply_reference, is_image_question, resolve_reply_reference'),
    FILES[3]: ('ConversationState', ['observe', 'window_candidate'], 'from .message_references import is_image_question, reply_message_id'),
    FILES[4]: ('AIAssistantDialogRuntimeMixin', ['quote_target_available', 'send_quoted_text'], None),
}
diffs, hashes, originals = [], {}, {}
for name in FILES:
    local = (ROOT/name).read_text(encoding='utf-8-sig')
    original = before.get(name, b'').decode('utf-8-sig')
    if name in patches:
        assert original, 'Missing deployed conversation baseline: ' + name
        cls, names, added_import = patches[name]
        content = original.replace('\r\n', '\n')
        for function in names:
            content = replace(content, local, function, cls)
        if added_import:
            assert 'from .message_references import ' not in content, 'Reference release already present; review baseline'
            anchor = 'from .message_bridge import _extract_message_id' if name == FILES[2] else 'from .message_utils import build_message_record'
            assert content.count(anchor) == 1
            content = content.replace(anchor, anchor + '\n' + added_import, 1)
        if original.count('\r\n') > original.count('\n') * 0.9:
            content = content.replace('\n', '\r\n')
    else:
        assert not original, 'New module already exists; review baseline'
        content = local
    tree = ast.parse(content, filename=name)
    assert not any(isinstance(node, ast.ImportFrom) and node.module == '__future__' and any(alias.name == 'annotations' for alias in node.names) for node in ast.walk(tree))
    data = content.encode('utf-8')
    output = HERE/'source'/name
    output.parent.mkdir(parents=True, exist_ok=True)
    output.write_bytes(data)
    saved = HERE/'before'/name
    saved.parent.mkdir(parents=True, exist_ok=True)
    if name in before:
        saved.write_bytes(before[name])
    hashes[name] = hashlib.sha256(data).hexdigest()
    originals[name] = hashlib.sha256(before[name]).hexdigest() if name in before else None
    diff = list(difflib.unified_diff(original.splitlines(True), content.splitlines(True), fromfile=name+'.before', tofile=name))
    diffs.extend(diff)
    print(name, 'changed_lines', sum(line.startswith(('+', '-')) for line in diff)-2)
(HERE/'review.diff').write_text(''.join(diffs), encoding='utf-8')
(HERE/'files.json').write_text(json.dumps(FILES, indent=2), encoding='utf-8')
(HERE/'manifest.json').write_text(json.dumps({'hashes': hashes, 'originals': originals}, indent=2), encoding='utf-8')
with tarfile.open(HERE/'source.tar.gz', 'w:gz') as archive:
    for name in FILES:
        archive.add(HERE/'source'/name, arcname=name)
print('SOURCE_PACKAGE_READY', len(FILES))
