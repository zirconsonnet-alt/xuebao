import asyncio,re
import bot
from src.support.ai import config,get_llm_upstream_context
from src.support.core import tool_registry
from src.services._ai.api_runtime import AIAssistantApiRuntimeMixin
from src.services._ai.tool_runtime import AIAssistantToolRuntimeMixin
class Probe(AIAssistantApiRuntimeMixin,AIAssistantToolRuntimeMixin):
 model=config.model
 temperature=0.7
 tools_enable=True
 tarot_enable=True
 memes_enable=True
 thinking_enable=False
 def __init__(self,text): self.msg_list=[{'role':'user','content':text}]
 def clean_invalid_tool_calls(self): pass
 def add_message(self,record): self.msg_list.append(record)
 def _get_client_for_model(self,model): return get_llm_upstream_context(model).client
 async def send_text(self,message): raise AssertionError('Unexpected failure feedback: '+str(message))
probe=Probe('Reply only OK. Do not call any tools.')
tools=probe._get_openai_tools_schema(exclude_categories=[],tools_enable=True,context={})
names=[t['function']['name'] for t in tools]
assert len(names)==62,(len(names),names)
assert all(re.fullmatch(r'[a-zA-Z0-9_-]{1,64}',n) for n in names),names
assert len(set(names))==62
print('PROBE_TOOL_SCHEMA_OK',len(names),flush=True)
result=asyncio.run(probe.call_api())
assert 'OK' in result,result
print('PROBE_FULL_RUNTIME_CHAT_OK',result,flush=True)
probe=Probe('请先调用 query_law_docs，query 参数固定为“荣誉群主”，source 固定为 faq，再根据工具结果简短回答。')
result=asyncio.run(probe.call_api())
tool_records=[r for r in probe.msg_list if r.get('role')=='tool']
assert tool_records,('No tool actually executed',result)
import json
assert all(json.loads(r['content']).get('success') for r in tool_records),tool_records
assert result and '所有模型都不可用' not in result and '调用失败' not in result,result
print('PROBE_FULL_RUNTIME_REAL_TOOL_OK','tool_results',len(tool_records),'reply_length',len(result),flush=True)
