import asyncio
import json
import re
import bot
from types import SimpleNamespace
from src.support.ai import config, get_llm_upstream_context
from src.services._ai.api_runtime import AIAssistantApiRuntimeMixin
from src.services._ai.dialog_runtime import AIAssistantDialogRuntimeMixin
from src.services._ai.tool_runtime import AIAssistantToolRuntimeMixin


def validate(messages):
    pending = set()
    for item in messages:
        if item.get('role') == 'tool':
            assert item.get('tool_call_id') in pending
            pending.remove(item['tool_call_id'])
        else:
            assert not pending
            pending = {call['id'] for call in item.get('tool_calls', [])}
    assert not pending


class Probe(AIAssistantDialogRuntimeMixin, AIAssistantApiRuntimeMixin, AIAssistantToolRuntimeMixin):
    model = config.model
    temperature = 0.7
    tools_enable = True
    tarot_enable = True
    memes_enable = True
    thinking_enable = False

    def __init__(self):
        self.msg_list = [{'role': 'system', 'content': '你是测试助手。根据工具结果简短回答，不调用其他工具。'}]
        for index in range(39):
            self.add_message({'role': 'user' if index % 2 == 0 else 'assistant', 'content': '历史对话' if index % 2 == 0 else '收到'})

    def _get_client_for_model(self, model):
        return get_llm_upstream_context(model).client

    async def send_text(self, message):
        raise AssertionError('Unexpected tool failure: ' + str(message))


async def main():
    config.max_msg_count = 40
    probe = Probe()
    tools = probe._get_openai_tools_schema(exclude_categories=[], tools_enable=True, context={})
    names = [item['function']['name'] for item in tools]
    assert len(names) == len(set(names)) == 62
    assert all(re.fullmatch(r'[a-zA-Z0-9_-]{1,64}', name) for name in names)
    client = probe._get_client_for_model(probe.model)
    print('PREFLIGHT_SCHEMAS_OK', len(names), flush=True)
    real_create = client.chat.completions.create
    request_count = 0

    def create(**kwargs):
        nonlocal request_count
        validate(kwargs['messages'])
        request_count += 1
        return real_create(**kwargs)

    client.chat.completions.create = create
    for backend in ('internal', 'langgraph'):
        probe = Probe()
        probe.add_message({'role': 'user', 'content': '请查群规FAQ中的荣誉群主，必须调用 query_law_docs，query 为荣誉群主，source 为 faq。'})
        params = dict(model=probe.model, messages=probe._build_request_messages(), tools=tools, tool_choice={'type': 'function', 'function': {'name': 'query_law_docs'}}, extra_body={'thinking': {'type': 'disabled'}})
        first = client.chat.completions.create(**params).choices[0].message
        assert first.tool_calls
        context = {'service_config': {'tool_orchestrator': backend}}
        result = await probe._run_tool_loop(first_message=first, context=context, model=probe.model, client=client, temperature=0.7, exclude_categories=[], tools_enable=True, thinking_enable=False)
        assert result and '所有模型都不可用' not in result
        validate(probe.msg_list)
        assert any(item.get('role') == 'tool' and json.loads(item['content']).get('success') for item in probe.msg_list)
        probe.add_message({'role': 'user', 'content': '再查一次同样内容。'})
        calls = [SimpleNamespace(id=f'parallel_{backend}_{i}', function=SimpleNamespace(name='query_law_docs', arguments=json.dumps({'query': '荣誉群主', 'source': 'faq'}, ensure_ascii=False))) for i in range(2)]
        result = await probe._run_tool_loop(first_message=SimpleNamespace(content='', tool_calls=calls), context={'service_config': {'tool_orchestrator': backend}}, model=probe.model, client=client, temperature=0.7, exclude_categories=[], tools_enable=True, thinking_enable=False)
        assert result and '所有模型都不可用' not in result
        validate(probe.msg_list)
        assert all(json.loads(item['content']).get('success') for item in probe.msg_list if item.get('role') == 'tool')
        print('PREFLIGHT_REAL_TOOL_LONG_HISTORY_OK', backend, len(probe.msg_list), flush=True)
    print('PREFLIGHT_PASSED', 'real_api_requests', request_count, flush=True)


asyncio.run(main())
