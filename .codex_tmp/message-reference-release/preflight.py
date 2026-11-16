import ast
import asyncio
import inspect
import itertools
import json
from pathlib import Path
from types import SimpleNamespace

import bot
import src.app


class Patch:
    def __init__(self):
        self.originals = []

    def setattr(self, obj, name, value):
        self.originals.append((obj, name, getattr(obj, name)))
        setattr(obj, name, value)

    def restore(self):
        for obj, name, value in reversed(self.originals):
            setattr(obj, name, value)


# 使用同一份20项定向测试，生产镜像不额外安装测试依赖。
test_path = Path('/tmp/reference_tests.py')
tree = ast.parse(test_path.read_text(encoding='utf-8'))
cases = []
for node in tree.body:
    if isinstance(node, ast.FunctionDef) and node.name.startswith('test_'):
        parameters = {}
        for decorator in node.decorator_list:
            assert isinstance(decorator, ast.Call) and ast.unparse(decorator.func) == 'pytest.mark.parametrize'
            parameters[ast.literal_eval(decorator.args[0])] = ast.literal_eval(decorator.args[1])
        node.decorator_list = []
        cases.append((node.name, parameters))
tree.body = [node for node in tree.body if not isinstance(node, ast.Import) or all(alias.name != 'pytest' for alias in node.names)]
namespace = {'__file__': str(test_path), '__name__': 'reference_preflight_tests'}
exec(compile(ast.fix_missing_locations(tree), str(test_path), 'exec'), namespace)
count = 0
for name, parameters in cases:
    for values in itertools.product(*parameters.values()):
        patch = Patch()
        arguments = dict(zip(parameters, values))
        if 'monkeypatch' in inspect.signature(namespace[name]).parameters:
            arguments['monkeypatch'] = patch
        try:
            namespace[name](**arguments)
            count += 1
        finally:
            patch.restore()
assert count == 20
print('PREFLIGHT_20_REFERENCE_CASES_OK', flush=True)


from src.support.ai import config, get_llm_upstream_context
from src.services._vision.tools import VisionToolMixin
from nonebot.adapters.onebot.v11 import Message, MessageSegment

client = get_llm_upstream_context('deepseek-flash').client
assert str(client.base_url).startswith('https://api.deepseek.com')
schema = {
    'type': 'function',
    'function': {'name': 'describe_image', 'description': '读取图片内容；需要知道图片里是什么时必须调用，图片编号来自消息。',
                 'parameters': {'type': 'object', 'properties': {'image_id': {'type': 'string'}, 'prompt': {'type': 'string'}}, 'required': ['image_id']}},
}


class LiveAssistant(namespace['Assistant']):
    async def _get_response(self, context):
        messages = list(self.msg_list)
        first = await asyncio.to_thread(client.chat.completions.create, model='deepseek-flash', messages=messages,
                                        tools=[schema], temperature=0, max_tokens=256, timeout=45,
                                        extra_body={'thinking': {'type': 'disabled'}})
        response = first.choices[0].message
        assert response.tool_calls and len(response.tool_calls) == 1, 'Real model did not select image tool'
        call = response.tool_calls[0]
        assert call.function.name == 'describe_image'
        arguments = json.loads(call.function.arguments)
        image_id = arguments['image_id']
        assert context['image_registry'][image_id] == self.expected_url, 'Real model selected wrong source image'
        vision = VisionToolMixin()
        async def describe(url, prompt=None):
            assert url == self.expected_url
            return '图片里是一只黑白猫，坐在绿色椅子上。'
        vision._describe_image_api = describe
        result = await vision.describe_image_core(user_id=7, group_id=123, image_id=image_id,
                                                  image_registry=context['image_registry'])
        messages.append({'role': 'assistant', 'content': response.content or '', 'tool_calls': [call.model_dump(exclude_none=True)]})
        messages.append({'role': 'tool', 'tool_call_id': call.id, 'content': json.dumps(result, ensure_ascii=False)})
        final = await asyncio.to_thread(client.chat.completions.create, model='deepseek-flash', messages=messages,
                                        temperature=0, max_tokens=256, timeout=45,
                                        extra_body={'thinking': {'type': 'disabled'}})
        text = final.choices[0].message.content
        assert text and '猫' in text
        return text


async def live_cases():
    event, image, stored = namespace['event'], namespace['image'], namespace['stored']
    FakeBot, State, DB = namespace['Bot'], namespace['ConversationState'], namespace['MemoryDB']
    old = 'https://example.test/old.png'
    transport = FakeBot({10: stored(10, image(old))})
    assistant = LiveAssistant(transport)
    assistant.expected_url = old
    question = event(65, message=MessageSegment.reply(10) + Message('雪豹，这张图里是什么？'))
    outcome = await assistant.reply(question, {'_conversation_records': []})
    assert outcome['delivered'] and transport.sent[-1]['message'][0].data['id'] == '10'
    print('PREFLIGHT_REAL_DEEPSEEK_OLD_QUOTE_SOURCE_AND_NATIVE_REPLY_OK', flush=True)
    state = State(DB(), 99)
    mine, other = 'https://example.test/mine.png', 'https://example.test/other.png'
    state.observe(event(10, message=image(mine)))
    state.observe(event(11, message=image(other), user=8))
    question = event(12, '雪豹，我刚刚发的图片是什么？')
    current = state.observe(question)
    transport = FakeBot({10: stored(10, image(mine), user=7)})
    assistant = LiveAssistant(transport)
    assistant.expected_url = mine
    outcome = await assistant.reply(question, namespace['config'](state, current))
    assert outcome['delivered'] and transport.sent[-1]['message'][0].data['id'] == '10'
    print('PREFLIGHT_REAL_DEEPSEEK_OWN_IMAGE_WITH_DISTRACTOR_OK', flush=True)


asyncio.run(live_cases())
print('MESSAGE_REFERENCE_PREFLIGHT_PASSED', flush=True)
