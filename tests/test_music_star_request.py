from pathlib import Path
import sys
from types import SimpleNamespace

import pytest
from nonebot.adapters.onebot.v11 import GroupMessageEvent, Message, MessageSegment
from nonebot.matcher import current_matcher

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from src.services._ai import command_history as history
from src.services._ai.conversation_state import ConversationState
from src.support.db import GroupDatabase


def event(text, mid=1):
    return GroupMessageEvent(time=0, self_id=99, post_type='message', message_type='group',
                             sub_type='normal', user_id=7, group_id=123, message_id=mid,
                             message=Message(text), raw_message=text, font=0,
                             sender={'user_id':7,'nickname':'群友','role':'member'})


@pytest.fixture
def command_state(tmp_path, monkeypatch):
    db = GroupDatabase(group_id=123, data_root=tmp_path)
    state = ConversationState(db,99)
    monkeypatch.setattr(history,'_state',lambda *_args:state)
    yield state,db
    db.conn.close()


@pytest.mark.asyncio
@pytest.mark.parametrize('prefix',['*','/'])
async def test_direct_command_records_real_music_delivery_without_a_model(command_state,prefix):
    state,db=command_state
    matcher=SimpleNamespace(state={})
    await history.before_command(matcher,event(prefix+'点歌 slay Funk'),{})
    token=current_matcher.set(matcher)
    try:
        await history.record_api_result(SimpleNamespace(),None,'send_group_msg',{
            'group_id':123,'message':Message(MessageSegment('music',{'type':'custom','title':'slay Funk','audio':'https://secret.test/audio?token=hidden'})),
        },{'message_id':101})
    finally:
        current_matcher.reset(token)
    await history.after_command(matcher,None)
    task=state.tasks[-1]
    assert task['request_text']==prefix+'点歌 slay Funk'
    assert task['delivered'] and task['response_id']==101
    assert '音乐卡片：slay Funk' in task['reply']
    assert 'hidden' not in str(task)
    assert state.active_window() is not None
    assert state.active_window()['root_id'] == 1
    restored=ConversationState(db,99)
    assert restored.tasks[-1]['tools'][0]['result']['operations'][0]['message_id']==101


@pytest.mark.asyncio
async def test_command_api_failure_is_not_recorded_as_success(command_state):
    state,_=command_state
    matcher=SimpleNamespace(state={})
    await history.before_command(matcher,event('*点歌 slay Funk'),{})
    token=current_matcher.set(matcher)
    try:
        await history.record_api_result(SimpleNamespace(),RuntimeError('private raw error'),'send_group_msg',{'message':'卡片'},None)
    finally:
        current_matcher.reset(token)
    await history.after_command(matcher,None)
    task=state.tasks[-1]
    assert task['status']=='api_failed' and not task['delivered']
    assert task['operations'][0]['success'] is False
    assert 'private raw error' not in str(task)


@pytest.mark.asyncio
async def test_song_selection_continuation_keeps_original_command_context(command_state):
    state,_=command_state
    first=SimpleNamespace(state={})
    await history.before_command(first,event('/点歌 slay Funk'),{})
    resumed=SimpleNamespace(state=dict(first.state))
    await history.before_command(resumed,event('1',mid=2),{})
    token=current_matcher.set(resumed)
    try:
        await history.record_api_result(SimpleNamespace(),None,'send_group_msg',{'message':'已选择 slay Funk'},{'message_id':102})
    finally:
        current_matcher.reset(token)
    assert len(state.tasks)==1 and state.tasks[-1]['message_id']==1
    assert state.tasks[-1]['request_text']=='/点歌 slay Funk'
    assert 'slay Funk' in state.tasks[-1]['reply']


@pytest.mark.asyncio
async def test_sensitive_command_arguments_do_not_enter_model_history(command_state):
    state,_=command_state
    matcher=SimpleNamespace(state={})
    await history.before_command(matcher,event('/添加cookie PRIVATE_VALUE'),{})
    token=current_matcher.set(matcher)
    try:
        await history.record_api_result(SimpleNamespace(),None,'send_group_msg',{'message':'PRIVATE_VALUE'},{'message_id':103})
    finally:
        current_matcher.reset(token)
    assert 'PRIVATE_VALUE' not in str(list(state.tasks))
    assert 'PRIVATE_VALUE' not in str(list(state.recent))


@pytest.mark.asyncio
@pytest.mark.parametrize('prefix',['*','/'])
async def test_real_nonebot_command_dispatch_and_result_hooks(command_state,monkeypatch,prefix):
    import nonebot
    import nonebot.message as message_runtime
    from nonebot.adapters.onebot.v11 import Bot

    try:
        driver=nonebot.get_driver()
    except ValueError:
        nonebot.init()
        driver=nonebot.get_driver()
    monkeypatch.setattr(driver.config,'command_start',{'*','/'})
    monkeypatch.setattr(message_runtime,'_run_preprocessors',set())
    monkeypatch.setattr(message_runtime,'_run_postprocessors',set())
    monkeypatch.setattr(Bot,'_calling_api_hook',set())
    monkeypatch.setattr(Bot,'_called_api_hook',set())
    monkeypatch.setattr(history,'_REGISTERED',False)
    history.register_command_history()
    sent=[]

    async def api(_bot,name,**data):
        assert name=='send_group_msg'
        sent.append(data['message'])
        return {'message_id':9001}

    transport=Bot(SimpleNamespace(config=driver.config,_call_api=api,get_name=lambda:'OneBot V11'),'99')
    matcher=nonebot.on_command('__history_probe__',priority=-5,block=True)

    @matcher.handle()
    async def handle(bot:Bot,event:GroupMessageEvent):
        await bot.send_group_msg(group_id=123,message=Message(MessageSegment('music',{'type':'custom','title':'slay Funk'})))

    try:
        await message_runtime.handle_event(transport,event(prefix+'__history_probe__ slay Funk'))
    finally:
        matcher.destroy()
    state,_=command_state
    assert len(sent)==1
    assert state.tasks[-1]['response_id']==9001
    assert state.tasks[-1]['operations'][0]['api']=='send_group_msg'
