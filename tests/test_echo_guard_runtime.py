import asyncio
from types import SimpleNamespace

from src.services._ai.group_reply import GroupReplyMixin


class EchoAssistant(GroupReplyMixin):
    character = SimpleNamespace(name="雪豹")
    nickname = None

    def __init__(self, responses):
        self.responses = list(responses)
        self.calls = []
        self.msg_list = [
            {"role": "system", "content": "你是雪豹。"},
            {"role": "user", "content": "雪豹，你觉得我说的对不对？"},
        ]

    async def call_api(self, context):
        self.calls.append(([dict(item) for item in self.msg_list], context))
        return self.responses.pop(0)


def _context():
    return {
        "message": "雪豹，你觉得我说的对不对？",
        "service_config": {
            "_conversation_user_text": "雪豹，你觉得我说的对不对？",
        },
        "_task_tool_results": [],
    }


def test_exact_echo_is_rejected_and_retried_once_with_correction():
    assistant = EchoAssistant([
        "雪豹，你觉得我说的对不对？",
        "我觉得你说得对，至少从你这句判断来看是这样。",
    ])
    result = asyncio.run(assistant._get_response(_context()))
    assert result == "我觉得你说得对，至少从你这句判断来看是这样。"
    assert len(assistant.calls) == 2
    assert any(
        item["role"] == "system" and "没有回答问题" in item["content"]
        for item in assistant.calls[1][0]
    )
    # 重试提示不得污染后续对话上下文。
    assert len(assistant.msg_list) == 2


def test_punctuation_or_name_prefix_echo_is_also_rejected():
    assistant = EchoAssistant(["你觉得我说的对不对"])
    assert asyncio.run(assistant._get_response(_context())) == ""
    assert len(assistant.calls) == 2


def test_echo_after_retry_is_silenced_instead_of_sent():
    assistant = EchoAssistant([
        "雪豹，你觉得我说的对不对？",
        "你觉得我说的对不对？",
    ])
    assert asyncio.run(assistant._get_response(_context())) == ""
    assert len(assistant.calls) == 2


def test_echo_with_tool_results_is_not_replayed_to_avoid_duplicate_side_effects():
    assistant = EchoAssistant(["雪豹，你觉得我说的对不对？"])
    context = _context()
    context["_task_tool_results"] = [{"name": "some_tool", "result": {"success": True}}]
    assert asyncio.run(assistant._get_response(context)) == ""
    assert len(assistant.calls) == 1
