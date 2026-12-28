import asyncio
from pathlib import Path
import sys
from types import SimpleNamespace

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from src.services._ai.config_runtime import AIAssistantConfigRuntimeMixin
from src.services._ai.dialog_runtime import AIAssistantDialogRuntimeMixin
from src.support.core import TTSType


@pytest.mark.parametrize('scope', ['group', 'private'])
def test_new_assistant_defaults_to_text(scope, tmp_path, monkeypatch):
    import src.services._ai.config_runtime as config_runtime
    saved = {}
    db = SimpleNamespace(get_config=lambda *args: saved.get('config'),
                         upsert_config=lambda *args: saved.update(config=dict(args[-1])))
    monkeypatch.setattr(config_runtime, '_get_assistant_config_db', lambda: db)
    assistant = AIAssistantConfigRuntimeMixin()
    assistant.server_type, assistant.server_id = scope, 123
    assistant.config_path = tmp_path / f'{scope}_123.json'
    assistant._config = assistant._load_config()
    assert assistant.voice_enable is False


def test_new_group_service_defaults_to_text():
    from src.services.ai import AIService
    assert AIService.default_config['voice_enable'] is False


@pytest.mark.parametrize('scope', ['group', 'private'])
@pytest.mark.parametrize('backend', ['local', 'tencent'])
def test_voice_send_failure_falls_back_to_text_once(scope, backend):
    assistant = AIAssistantDialogRuntimeMixin()
    assistant.server_type, assistant.server_id = scope, 123
    assistant.voice_enable, assistant.music_enable = True, False
    assistant.character = SimpleNamespace(tts_type=TTSType.LOCAL if backend == 'local' else TTSType.TENCENT, voice_id='voice')
    calls = []
    async def generated(*args, **kwargs): return 'voice.mp3'
    async def failed(*args, **kwargs):
        calls.append('audio')
        return None
    async def text(message, **kwargs):
        calls.append(('text', message))
        return {'message_id': 42}
    assistant.speech_generator = SimpleNamespace(gen_speech=generated)
    assistant.send_audio, assistant.send_voice_tencent, assistant.send_text = failed, failed, text
    result = asyncio.run(assistant.send('你好，我在。'))
    assert calls == ['audio', ('text', '你好，我在。')]
    assert result == {'message_id': 42}


def test_successful_voice_does_not_send_duplicate_text():
    assistant = AIAssistantDialogRuntimeMixin()
    assistant.voice_enable, assistant.music_enable = True, False
    assistant.character = SimpleNamespace(tts_type=TTSType.LOCAL, voice_id='voice')
    async def generated(*args, **kwargs): return 'voice.mp3'
    async def delivered(*args, **kwargs): return {'message_id': 42}
    async def forbidden(*args, **kwargs): pytest.fail('语音成功不得重复发文字')
    assistant.speech_generator = SimpleNamespace(gen_speech=generated)
    assistant.send_audio, assistant.send_text = delivered, forbidden
    assert asyncio.run(assistant.send('你好，我在。')) == {'message_id': 42}


def test_old_voice_settings_reset_once_and_later_manual_enable_survives(tmp_path):
    from src.services._ai.config_runtime import migrate_text_reply_defaults, TEXT_REPLY_DEFAULTS_KEY
    from src.support.db import AIAssistantStateDatabase, GroupDatabase
    db = AIAssistantStateDatabase(db_path=tmp_path / 'ai_assistant' / 'assistant_state.db')
    group = GroupDatabase(group_id=123, data_root=tmp_path)
    try:
        for scope in ('group', 'private'):
            db.upsert_config(scope, 123, {'voice_enable': True, 'nickname': '保留昵称'})
        group.upsert_service_config('ai', {'enabled': True, 'voice_enable': True, 'music_enable': False})
        assert migrate_text_reply_defaults(tmp_path) == 3
        for scope in ('group', 'private'):
            value = db.get_config(scope, 123)
            assert value['voice_enable'] is False and value['nickname'] == '保留昵称'
            assert value[TEXT_REPLY_DEFAULTS_KEY] is True
            value['voice_enable'] = True
            db.upsert_config(scope, 123, value)
        value = group.get_service_config('ai')
        assert value['voice_enable'] is False and value['enabled'] is True and value['music_enable'] is False
        value['voice_enable'] = True
        group.upsert_service_config('ai', value)
        assert migrate_text_reply_defaults(tmp_path) == 0
        assert db.get_config('private', 123)['voice_enable'] is True
        assert group.get_service_config('ai')['voice_enable'] is True
    finally:
        db.close()
        group.conn.close()


@pytest.mark.parametrize('command,expected', [('开启语音', True), ('关闭语音', False), ('语音开关', True)])
def test_private_voice_commands_change_only_current_user(command, expected, monkeypatch):
    import ast
    from nonebot.adapters.onebot.v11 import PrivateMessageEvent
    source = ast.parse((Path(__file__).resolve().parents[1] / 'src/app.py').read_text(encoding='utf-8'))
    handler = next(node for node in source.body if isinstance(node, ast.AsyncFunctionDef)
                   and any('ai_private_voice.handle' in ast.unparse(decorator) for decorator in node.decorator_list))
    handler.decorator_list = []
    assistant = SimpleNamespace(voice_enable=False, black_list=[])
    sent = []
    async def send(text): sent.append(text)
    namespace = dict(PrivateMessageEvent=PrivateMessageEvent, Bot=object, Command=lambda: None,
                     get_private_ai_manager=lambda: SimpleNamespace(
                         get_private_server=lambda uid, self_id=None: assistant,
                     ),
                     ai_private_voice=SimpleNamespace(send=send))
    exec(compile(ast.fix_missing_locations(ast.Module(body=[handler], type_ignores=[])), 'private_voice', 'exec'), namespace)
    from src.support import authorization
    from operation_helpers import source
    from unittest.mock import AsyncMock
    monkeypatch.setattr(authorization, "_seen", {})
    monkeypatch.setattr(authorization, "_pending", {})
    bot = SimpleNamespace(send_private_msg=AsyncMock(return_value={"message_id": 478}), delete_msg=AsyncMock())
    async def run():
        event = source(command, user_id=7)
        event.group_id = None
        await namespace['_'](bot, event, (command,))
        assert assistant.voice_enable is False
        if expected:
            reply = source("确认", user_id=7, message_id=11)
            reply.group_id = None
            assert await authorization.respond(reply)
        assert assistant.voice_enable is expected
        assert bot.send_private_msg.await_count == (2 if expected else 1)
    asyncio.run(run())


@pytest.mark.parametrize('scope', ['group', 'private'])
def test_tencent_voice_uses_current_bot_group_api_and_never_private_qq_as_group(scope):
    assistant = AIAssistantDialogRuntimeMixin()
    assistant.server_type, assistant.server_id = scope, 123
    calls = []
    async def api(name, **data):
        calls.append((name, data))
        return {'message_id': 42}
    assistant._get_runtime_bot = lambda: SimpleNamespace(call_api=api)
    assistant._record_group_audio_output = lambda **kwargs: None
    receipt = asyncio.run(assistant.send_voice_tencent('voice-id', '你好'))
    if scope == 'group':
        assert calls == [('send_group_ai_record', {'group_id': '123', 'character': 'voice-id', 'text': '你好'})]
        assert receipt == {'message_id': 42}
    else:
        assert not calls and receipt is None
