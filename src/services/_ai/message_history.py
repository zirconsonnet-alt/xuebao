"""保持工具调用和结果完整的对话历史处理。"""

from typing import Any


def tool_history_blocks(messages: list[dict[str, Any]]) -> list[list[dict[str, Any]]]:
    blocks = []
    index = 0
    while index < len(messages):
        message = messages[index]
        calls = message.get("tool_calls") if message.get("role") == "assistant" else None
        if calls:
            expected = [call.get("id") for call in calls]
            end = index + 1
            while end < len(messages) and messages[end].get("role") == "tool":
                end += 1
            actual = [item.get("tool_call_id") for item in messages[index + 1:end]]
            if (
                all(expected)
                and len(set(expected)) == len(expected)
                and len(actual) == len(expected)
                and set(actual) == set(expected)
            ):
                blocks.append(messages[index:end])
            index = end
            continue
        if message.get("role") != "tool":
            blocks.append([message])
        index += 1
    return blocks


def sanitize_tool_history(messages: list[dict[str, Any]]) -> list[dict[str, Any]]:
    return [message for block in tool_history_blocks(messages) for message in block]


def trim_tool_history(
    messages: list[dict[str, Any]], *, max_count: int, max_length: int,
) -> list[dict[str, Any]]:
    blocks = tool_history_blocks(messages)
    prefix = []
    if blocks and blocks[0][0].get("role") == "system":
        prefix = blocks.pop(0)
    count = len(prefix) + sum(len(block) for block in blocks)
    length = sum(len(item.get("content") or "") for item in prefix)
    length += sum(len(item.get("content") or "") for block in blocks for item in block)
    # 当前最后一组必须完整保留，不能为了历史预算拆开正在执行的工具交换。
    while len(blocks) > 1 and (count > max_count or length > max_length):
        block = blocks.pop(0)
        count -= len(block)
        length -= sum(len(item.get("content") or "") for item in block)
    return [*prefix, *(item for block in blocks for item in block)]
