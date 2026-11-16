import asyncio
import importlib.metadata
import json
from pathlib import Path
import shutil
import subprocess
import bot
from src.support.ai import LocalSpeechGenerator
from src.services._ai.dialog_runtime import AIAssistantDialogRuntimeMixin
from nonebot_plugin_alconna import UniMessage
from nonebot_plugin_alconna.uniseg.adapters.onebot11.exporter import Onebot11MessageExporter


def audio_info(path):
    result = subprocess.run(['ffprobe', '-v', 'error', '-show_entries', 'format=duration:stream=codec_name', '-of', 'json', str(path)], capture_output=True, text=True, check=True)
    value = json.loads(result.stdout)
    assert float(value['format']['duration']) > 0
    assert value['streams'][0]['codec_name'] == 'mp3'
    return value


async def main():
    assert importlib.metadata.version('edge-tts') == '7.3.1'
    generator = LocalSpeechGenerator()
    path = await asyncio.wait_for(generator.gen_speech('你好，我是雪豹。语音功能已经恢复。', 'zh-CN-XiaoyiNeural', music_enable=False), timeout=35)
    assert path and Path(path).stat().st_size > 1000
    info = audio_info(path)
    print('PREFLIGHT_PROJECT_TTS_OK', 'bytes', Path(path).stat().st_size, 'duration', info['format']['duration'], flush=True)
    generator.music_path.mkdir(parents=True, exist_ok=True)
    subprocess.run(['ffmpeg', '-v', 'error', '-f', 'lavfi', '-i', 'sine=frequency=220:duration=3', '-y', str(generator.music_path/'probe-bgm.mp3')], check=True)
    mixed = await generator.mix_music(path)
    assert mixed and Path(mixed).exists()
    audio_info(mixed)
    print('PREFLIGHT_BGM_MIX_OK', flush=True)
    sent = []
    records = []
    async def capture(self, *args, **kwargs):
        segment = await Onebot11MessageExporter().media(self[0], None)
        assert segment.type == 'record'
        assert segment.data['file'].startswith('file:///app/data/speech/')
        sent.append(segment)
        return {'message_id': 12345}
    UniMessage.send = capture
    runtime = AIAssistantDialogRuntimeMixin()
    runtime._record_group_audio_output = lambda **kwargs: records.append(kwargs)
    await runtime.send_audio(mixed, transcript='语音诊断')
    assert len(sent) == len(records) == 1
    assert records[0]['message_result']['message_id'] == 12345
    assert records[0]['transcript'] == '语音诊断'
    shutil.copy2(path, '/preview/voice-test.mp3')
    print('PREFLIGHT_ONEBOT_RECORD_EXPORT_OK', flush=True)
    print('PREFLIGHT_PASSED', flush=True)


asyncio.run(main())
