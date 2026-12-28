import pytest
from nonebot.adapters.onebot.v11 import Message, MessageSegment

from src.support.tool_delivery import (
    answered_directly,
    capture_delivery,
    delivery_complete,
    has_answer,
    outstanding_answer,
    record_delivery,
)


def _delivered_rows(*messages, kind="message"):
    with capture_delivery() as rows:
        for index, message in enumerate(messages, 1):
            record_delivery({"message_id": index}, kind=kind, message=message)
    return list(rows)


def _matrix_cases():
    text = _delivered_rows(Message("已经查到完整结果。"))
    media = _delivered_rows(
        Message(MessageSegment.image("result.png")),
        kind="image",
    )
    text_and_media = _delivered_rows(
        Message("最终结果如下。") + MessageSegment.image("result.png"),
    )
    progress = _delivered_rows(Message("正在处理，请稍等…"))
    return [
        pytest.param(
            {
                "success": True,
                "delivered": True,
                "message": "已经查到完整结果。",
                "delivery": text,
            },
            (True, True, True),
            "",
            (),
            id="final-text",
        ),
        pytest.param(
            {
                "success": True,
                "delivered": True,
                "message": "执行成功",
                "delivery": media,
            },
            (False, False, False),
            "图片已发出",
            ("尚未完成", "没有可核实"),
            id="media-only",
        ),
        pytest.param(
            {
                "success": True,
                "delivered": True,
                "message": "最终结果如下。",
                "delivery": text_and_media,
            },
            (True, True, True),
            "",
            (),
            id="final-text-and-media",
        ),
        pytest.param(
            {
                "success": True,
                "delivered": True,
                "message": "正在处理，请稍等…",
                "delivery": progress,
            },
            (False, False, False),
            "没能核实",
            (),
            id="progress-only",
        ),
        pytest.param(
            {
                "success": True,
                "delivered": True,
                "partial": True,
                "message": "只发出图片和一半说明",
                "delivery": text_and_media,
            },
            (False, False, False),
            "只完成了一部分",
            ("图片已发出",),
            id="partial",
        ),
        pytest.param(
            {
                "success": True,
                "delivered": True,
                "pending": True,
                "message": "已发送过程说明",
                "delivery": text,
            },
            (False, False, False),
            "仍在处理",
            ("尚未完成",),
            id="pending",
        ),
        pytest.param(
            {
                "success": True,
                "delivered": True,
                "waiting_confirmation": True,
                "message": "已发送确认说明",
                "delivery": text,
            },
            (False, False, False),
            "等待确认",
            ("尚未完成",),
            id="waiting-confirmation",
        ),
        pytest.param(
            {
                "success": False,
                "delivered": True,
                "message": "没有查到记录",
                "delivery": text,
            },
            (False, False, False),
            "没有查到记录",
            ("未完成",),
            id="failure",
        ),
        pytest.param(
            {
                "success": True,
                "delivered": True,
                "parameter_error": True,
                "message": "缺少必填参数",
                "delivery": text,
            },
            (False, False, False),
            "参数",
            ("未执行",),
            id="parameter-error",
        ),
        pytest.param(
            {
                "success": True,
                "delivered": False,
                "not_submitted": True,
                "message": "条件未满足，尚未提交",
                "delivery": text,
            },
            (False, False, False),
            "尚未提交",
            (),
            id="not-submitted",
        ),
        pytest.param(
            {},
            (False, False, False),
            "没有可核实",
            (),
            id="empty-result",
        ),
    ]


@pytest.mark.parametrize(
    ("result", "flags", "outstanding_contains", "outstanding_all"),
    _matrix_cases(),
)
def test_delivery_completion_matrix(
    result,
    flags,
    outstanding_contains,
    outstanding_all,
):
    assert (
        has_answer(result),
        delivery_complete(result),
        answered_directly(result),
    ) == flags
    outstanding = outstanding_answer(result)
    if not any(flags):
        assert outstanding
        assert outstanding_contains in outstanding
        assert all(part in outstanding for part in outstanding_all)
        assert "全部办好" not in outstanding
        assert "全部完成" not in outstanding
    else:
        assert outstanding == ""


def test_explicit_success_compatibility_entries_remain_usable():
    answered = {"success": True, "answered": True}
    final_text = {
        "success": True,
        "delivered": True,
        "message": "查询完成，结果是四号窗口。",
        "delivery": _delivered_rows(Message("查询完成，结果是四号窗口。")),
    }
    for result in (answered, final_text):
        assert has_answer(result)
        assert delivery_complete(result)
        assert answered_directly(result)
        assert outstanding_answer(result) == ""

    assert not delivery_complete({
        "success": True,
        "answered": True,
        "delivered": False,
    })
    assert not delivery_complete({
        "success": True,
        "delivered": True,
        "answered": True,
        "delivery": _delivered_rows(
            Message(MessageSegment.image("only.png")),
            kind="image",
        ),
    })


def test_progress_message_without_rows_stays_incomplete():
    result = {
        "success": True,
        "delivered": True,
        "message": "正在生成，请稍候。",
    }
    assert not has_answer(result)
    assert not delivery_complete(result)
    assert not answered_directly(result)
    assert "没能核实" in outstanding_answer(result)


def test_answered_false_blocks_completion_even_with_delivered_text():
    result = {
        "success": True,
        "delivered": True,
        "answered": False,
        "message": "这只是中间说明。",
        "delivery": _delivered_rows(Message("这只是中间说明。")),
    }
    assert not has_answer(result)
    assert not delivery_complete(result)
    assert not answered_directly(result)
    assert "尚未完成最终答复" in outstanding_answer(result)


def test_empty_or_non_mapping_results_do_not_claim_completion():
    for result in ({}, None):
        assert not has_answer(result)
        assert not delivery_complete(result)
        assert not answered_directly(result)
        assert "没有可核实" in outstanding_answer(result)
