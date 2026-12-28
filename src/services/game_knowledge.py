"""按需查询项目内实际维护的游戏规则。"""

import re
from pathlib import Path
from typing import Literal

from pydantic import BaseModel, Field

from src.support.core import ToolDefinition, tool_registry


_DOCS = {
    "werewolf": Path("docs") / "werewolf.md",
    "turtle_soup": Path("docs") / "turtle-soup.md",
    "math24": Path("docs") / "math-game.md",
}

_FALLBACK = {
    "werewolf": (
        "## 开局\n"
        "发送“雪豹杀 启动”，依次选择模式、人数、角色和 AI 候补，再报名。"
        "标准模式为 5～11 人，采用屠边；娱乐模式保持屠城。只有标准模式八至十一人保留警长。11 人局包含白狼王。\n\n"
        "## 操作\n"
        "白天按程序公布的顺序发言；投票在群内提交。夜间按本人角色提示行动。"
        "AI 发言正文最多 160 字，投票、上警和弃权只发一条简短通知。\n\n"
        "## 费用与奖励\n"
        "纯真人局不扣积分；启用 AI 候补时，发起者按正式入局的候补人数每人 2 积分支付。"
        "胜方真人每人每日最多获得 6 积分，并与其他四款游戏共享每日 15 分奖励上限。"
    ),
    "turtle_soup": (
        "## 模式\n"
        "海龟汤可由雪豹亲自主持，也可由独立主持人出题、雪豹陪玩。"
        "两种 AI 模式每局发起者支付 5 积分；真人主持免费。\n\n"
        "## 操作\n"
        "正式提问须以问号结尾；可用“提示”“线索”“汤面”。"
        "只有发起者可以主动结束并公布汤底，连续 10 分钟没有有效操作也会结束。\n\n"
        "## 奖励\n"
        "正式猜中者每次获得 3 积分，每人每日最多 6 分，并与其他四款游戏共享每日 15 分上限。"
    ),
    "math24": (
        "## 规则\n"
        "每局给出四个数字，使用加减乘除和括号，使结果等于 24。"
        "普通局与最多 10 题的连战都不扣积分。\n\n"
        "## 奖励\n"
        "每题正式答对者获得 1 积分，每人每日最多 3 分，并与其他四款游戏共享每日 15 分上限。"
    ),
}


class GameKnowledgeInput(BaseModel):
    game: Literal["werewolf", "turtle_soup", "math24"]
    topic: str = Field(default="", max_length=120)


def _sections(text):
    current = {"heading": "概述", "lines": []}
    result = []
    for line in str(text or "").splitlines():
        if re.match(r"^#{2,3}\s+", line):
            if current["lines"]:
                result.append(current)
            current = {"heading": re.sub(r"^#{2,3}\s+", "", line).strip(), "lines": []}
            continue
        current["lines"].append(line)
    if current["lines"]:
        result.append(current)
    return [
        {
            "heading": item["heading"],
            "content": "\n".join(item["lines"]).strip(),
        }
        for item in result
        if "\n".join(item["lines"]).strip()
    ]


def _load_sections(game):
    path = _DOCS[game]
    try:
        return _sections(path.read_text(encoding="utf-8")), str(path)
    except OSError:
        return _sections(_FALLBACK[game]), "内置规则"


def _topic_terms(topic):
    value = re.sub(r"[\s，,。.!！?？:：;；]+", " ", str(topic or "")).strip()
    terms = [item for item in value.split() if item]
    aliases = {
        "角色": ("角色", "神职", "狼人", "猎人", "女巫", "预言家", "骑士", "守卫", "白痴"),
        "模式": ("模式", "标准", "娱乐", "人数"),
        "费用": ("积分", "费用", "收费", "扣分", "奖励"),
        "流程": ("开局", "报名", "流程", "发言", "投票", "结束"),
        "操作": ("操作", "提问", "提示", "线索", "汤面", "命令"),
    }
    for key, values in aliases.items():
        if key in value:
            terms.extend(values)
    return tuple(dict.fromkeys(term.lower() for term in terms))


def search_game_knowledge(game, topic="", *, max_chars=2400):
    if game not in _DOCS:
        return {
            "success": False,
            "message": "只支持查询雪豹杀、海龟汤和 24 点。",
        }
    sections, source = _load_sections(game)
    terms = _topic_terms(topic)
    scored = []
    for index, section in enumerate(sections):
        haystack = f"{section['heading']}\n{section['content']}".lower()
        score = sum(haystack.count(term) for term in terms)
        if terms and section["heading"].lower() in terms:
            score += 5
        scored.append((score, -index, section))
    if terms:
        scored.sort(reverse=True)
        selected = [item for score, _index, item in scored if score > 0][:3]
    else:
        selected = sections[:3]
    if not selected:
        selected = sections[:3]
    content = ""
    for section in selected:
        block = f"{section['heading']}\n{section['content']}".strip()
        if content and len(content) + len(block) + 2 > max_chars:
            break
        content = f"{content}\n\n{block}".strip()
    return {
        "success": True,
        "message": f"已从 {source} 查询 {game} 的实际规则。",
        "data": {
            "game": game,
            "topic": str(topic or "").strip(),
            "source": source,
            "headings": [item["heading"] for item in selected],
            "content": content[:max_chars],
        },
    }


_registered = False


def register_game_knowledge_tools():
    global _registered
    if _registered:
        return

    async def execute(args, context):
        try:
            normalized = dict(args or {})
            aliases = {
                "狼人杀": "werewolf",
                "雪豹杀": "werewolf",
                "海龟汤": "turtle_soup",
                "24点": "math24",
                "24 点": "math24",
            }
            normalized["game"] = aliases.get(
                str(normalized.get("game") or ""),
                normalized.get("game"),
            )
            value = GameKnowledgeInput(**normalized)
            return search_game_knowledge(value.game, value.topic)
        except Exception as exc:
            return {
                "success": False,
                "message": f"游戏知识查询失败：{type(exc).__name__}",
            }

    tool_registry.register(
        ToolDefinition(
            name="search_game_knowledge",
            description=(
                "按需查询雪豹杀、海龟汤或 24 点的实际规则、模式、角色、操作、"
                "结束条件或费用。只读取项目维护帮助，不创建游戏、不扣积分。"
            ),
            parameters=GameKnowledgeInput.model_json_schema(),
            handler=execute,
            category="game_help",
        )
    )
    _registered = True


__all__ = [
    "GameKnowledgeInput",
    "register_game_knowledge_tools",
    "search_game_knowledge",
]
