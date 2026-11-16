from src.support.ai import config,get_llm_models_to_try,get_llm_upstream_context
assert get_llm_models_to_try()==['deepseek-flash']
upstream=get_llm_upstream_context(config.model)
assert upstream.base_url=='https://api.deepseek.com/v1'
client=upstream.client
params={'model':config.model,'max_tokens':128,'extra_body':{'thinking':{'type':'disabled'}}}
result=client.chat.completions.create(messages=[{'role':'user','content':'Reply OK.'}],**params)
assert result.choices[0].message.content
print('OFFICIAL_CHAT_OK',result.model,result.choices[0].message.content)
tools=[{'type':'function','function':{'name':'integration_probe','description':'A harmless integration test returning OK.','parameters':{'type':'object','properties':{},'required':[]}}}]
messages=[{'role':'user','content':'Call integration_probe once.'}]
result=client.chat.completions.create(messages=messages,tools=tools,tool_choice={'type':'function','function':{'name':'integration_probe'}},**params)
message=result.choices[0].message
assert message.tool_calls and message.tool_calls[0].function.name=='integration_probe'
messages.append(message.model_dump(exclude_none=True))
for call in message.tool_calls: messages.append({'role':'tool','tool_call_id':call.id,'content':'{"success":true,"result":"OK"}'})
result=client.chat.completions.create(messages=messages,tools=tools,tool_choice='none',**params)
assert result.choices[0].message.content
print('OFFICIAL_TOOL_ROUNDTRIP_OK',result.model,result.choices[0].message.content)
