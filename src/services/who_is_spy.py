"""谁是卧底：4～10 人、无白板、私聊投票，支持可选 AI 候补。"""

import asyncio
from collections import Counter
from dataclasses import dataclass, field
import json
import random
import re
from typing import Literal, Optional
import uuid

import nonebot
from nonebot import on_message
from nonebot.adapters.onebot.v11 import (
    GroupMessageEvent,
    Message,
    MessageSegment,
    PrivateMessageEvent,
)
from nonebot.internal.matcher import Matcher
from nonebot.internal.rule import Rule
from pydantic import BaseModel

from src.support.core import Services, ai_tool
from src.support.achievements import (
    format_new_achievements,
    record_game_result,
)
from src.support.economy_rewards import award_game_win
from src.support.group import wait_for_scoped
from src.support.points import format_points_insufficient_message

from .base import BaseService, check_enabled, config_property, service_action, service_message


MIN_PLAYERS = 4
MAX_PLAYERS = 10
SPEECH_SECONDS = 30
VOTE_SECONDS = 30
CIRCLED_SEAT_NUMBERS = '①②③④⑤⑥⑦⑧⑨⑩'
AI_PLAYER_NAMES = (
    '马勒', '勃拉姆斯', '贝多芬', '莫扎特', '舒伯特',
    '舒曼', '瓦格纳', '门德尔松', '柴可夫斯基',
    '李斯特', '肖邦', '巴赫', '维瓦尔第', '亨德尔',
    '肖斯塔科维奇', '拉赫玛尼诺夫', '海顿',
)
AI_PLAYER_PERSONAS = {
    '马勒': '严谨克制，先归纳共同点，再给出有把握的描述',
    '勃拉姆斯': '沉稳保守，措辞留有余地，不把话说满',
    '贝多芬': '直接强硬，句子短，判断感明显',
    '莫扎特': '轻快跳脱，善用生活化联想，但不跑题',
    '舒伯特': '温和细腻，偏好感官和使用体验',
    '舒曼': '感性而有画面感，表达简短清楚',
    '瓦格纳': '有气势，先强调最醒目的特征',
    '门德尔松': '条理清楚，表达优雅简洁',
    '柴可夫斯基': '关注情绪和体验，语气略带起伏',
    '李斯特': '鲜明张扬，但不夸张到暴露词语',
    '肖邦': '含蓄委婉，避免过于直白的表述',
    '巴赫': '寡言严谨，像在给词语列关键特征',
    '维瓦尔第': '明快活跃，偏好场景化描述',
    '亨德尔': '庄重简洁，常用用途或功能作描述',
    '肖斯塔科维奇': '冷峻克制，偶尔用反问式表达',
    '拉赫玛尼诺夫': '深沉舒缓，重视材质、氛围或质感',
    '海顿': '轻松幽默，保持一句短描述',
}
AI_DECISION_ATTEMPTS = 3
AI_SPEECH_MAX_CHARS = 80
_AI_ABSTAIN = object()
_AI_FAILED = object()
START_AI_ON_VALUES = {
    'ai', '人工智能', '候补', '开启', '开', '启用', '是', '1',
}
START_AI_OFF_VALUES = {
    '无ai', '关闭', '关', '不用', '不要', '否', '2',
}


def _event_plaintext(event) -> str:
    getter = getattr(event, 'get_plaintext', None)
    if callable(getter):
        return str(getter())
    message = event.get_message()
    extractor = getattr(message, 'extract_plain_text', None)
    return str(extractor() if callable(extractor) else message)


def parse_spy_start_params(text):
    player_count = None
    ai_enabled = None
    tokens = [
        token
        for token in re.split(r'[\s,，、]+', str(text or '').strip())
        if token
    ]
    for raw_token in tokens:
        token = raw_token.lower()
        count_text = token[:-1] if token.endswith('人') else token
        if token in START_AI_ON_VALUES:
            if ai_enabled is False:
                return None, None, 'AI 候补设置互相冲突。'
            ai_enabled = True
            continue
        if token in START_AI_OFF_VALUES:
            if ai_enabled is True:
                return None, None, 'AI 候补设置互相冲突。'
            ai_enabled = False
            continue
        if count_text.isdigit():
            count = int(count_text)
            if not MIN_PLAYERS <= count <= MAX_PLAYERS:
                return None, None, f'人数必须在 {MIN_PLAYERS}～{MAX_PLAYERS} 之间。'
            if player_count is not None:
                return None, None, '人数只能填写一次。'
            player_count = count
            continue
        if token == '人':
            continue
        return None, None, f'无法识别开局参数：{raw_token}'
    return player_count, ai_enabled, ''


WORD_PAIRS = (
    ("苹果", "梨"),
    ("牛奶", "豆浆"),
    ("咖啡", "茶"),
    ("钢琴", "吉他"),
    ("地铁", "公交车"),
    ("雪", "霜"),
    ("手机", "平板"),
    ("电影院", "剧院"),
    ("蛋糕", "面包"),
    ("游泳", "潜水"),
    ("医生", "护士"),
    ("老师", "教练"),
    ("长城", "故宫"),
    ("篮球", "排球"),
    ("小说", "漫画"),
    ("雨伞", "雨衣"),
    ("火锅", "烧烤"),
    ("口红", "唇膏"),
    ("望远镜", "显微镜"),
    ("猫", "狗"),
    ("飞机", "高铁"),
    ("夏天", "春天"),
    ("手表", "手环"),
    ("铅笔", "钢笔"),
)


@dataclass
class SpyLobby:
    host_id: int
    target_count: int
    players: dict = field(default_factory=dict)
    ai_enabled: bool = False
    event_id: str = field(default_factory=lambda: uuid.uuid4().hex)


@dataclass
class SpyGame:
    group_id: int
    self_id: str
    host_id: int
    target_count: int
    players: dict
    roles: dict
    civilian_word: str
    spy_word: str
    ai_players: set = field(default_factory=set)
    event_id: str = field(default_factory=lambda: uuid.uuid4().hex)
    alive: set = field(default_factory=set)
    inbox: asyncio.Queue = field(default_factory=asyncio.Queue)
    public_speeches: list = field(default_factory=list)
    vote_history: list = field(default_factory=list)
    revealed_roles: set = field(default_factory=set)
    seats: dict = field(default_factory=dict)
    phase: str = ""
    vote_accepting: bool = False
    vote_choices: dict = field(default_factory=dict)
    vote_wakeup: asyncio.Event = field(default_factory=asyncio.Event)
    started_event: asyncio.Event = field(default_factory=asyncio.Event)
    task: object = field(default=None, repr=False)
    status: str = "running"
    round_number: int = 0

    def __post_init__(self):
        self.alive = set(self.players)
        self.seats = {
            user_id: index
            for index, user_id in enumerate(self.players, 1)
        }

    def player_name(self, user_id):
        return self.players[user_id]

    def has_ai(self):
        return bool(self.ai_players)

    def has_human(self):
        return any(user_id not in self.ai_players for user_id in self.players)

    def display_markers_enabled(self):
        return self.has_ai() and self.has_human()

    def display_name(self, user_id):
        seat = self.seats.get(user_id, 0)
        seat_prefix = (
            CIRCLED_SEAT_NUMBERS[seat - 1]
            if 1 <= seat <= len(CIRCLED_SEAT_NUMBERS)
            else f'{seat}.'
        )
        marker = ''
        if self.display_markers_enabled():
            marker = '🤖' if user_id in self.ai_players else '👤'
        return f'{seat_prefix}{marker}{self.player_name(user_id)}'

    def mention(self, user_id):
        if user_id in self.ai_players:
            return MessageSegment.text(self.display_name(user_id))
        seat = self.seats.get(user_id, 0)
        seat_prefix = (
            CIRCLED_SEAT_NUMBERS[seat - 1]
            if 1 <= seat <= len(CIRCLED_SEAT_NUMBERS)
            else f'{seat}.'
        )
        marker = '👤' if self.display_markers_enabled() else ''
        return (
            MessageSegment.text(f'{seat_prefix}{marker}')
            + MessageSegment.at(int(user_id))
        )

    def alive_in_seat_order(self):
        return [
            user_id
            for user_id in self.players
            if user_id in self.alive
        ]

    def role_label(self, user_id):
        role = '卧底' if self.roles[user_id] == 'spy' else '平民'
        emoji = '🕵️' if role == '卧底' else '🐆'
        return f'{emoji} {role}'

    def word_for(self, user_id):
        return self.spy_word if self.roles[user_id] == 'spy' else self.civilian_word

    def resolve_target(self, value):
        text = str(value or '').strip()
        if not text:
            return None, "投票目标不能为空。"
        text = text.lstrip('@•· ')
        if text and text[0] in CIRCLED_SEAT_NUMBERS:
            seat = CIRCLED_SEAT_NUMBERS.index(text[0]) + 1
            target = next(
                (user_id for user_id, value in self.seats.items() if value == seat),
                None,
            )
            if target is None:
                return None, "投票序号不存在。"
            if target not in self.alive:
                return None, "该玩家已出局，不能投票给他。"
            return target, ""
        seat_match = re.match(r'^(\d{1,2})\s*(?:号)?$', text)
        if seat_match:
            seat = int(seat_match.group(1))
            target = next(
                (user_id for user_id, value in self.seats.items() if value == seat),
                None,
            )
            if target is None:
                return None, "投票序号不存在。"
            if target not in self.alive:
                return None, "该玩家已出局，不能投票给他。"
            return target, ""
        normalized = re.sub(r'^[①②③④⑤⑥⑦⑧⑨⑩][🤖👤]?', '', text).strip()
        for user_id in self.players:
            if normalized in {
                self.player_name(user_id),
                self.display_name(user_id),
            }:
                if user_id not in self.alive:
                    return None, "该玩家已出局，不能投票给他。"
                return user_id, ""
        return None, "未找到该玩家，请发送座位序号或完整玩家名。"

    def spies_alive(self):
        return [user_id for user_id in self.alive if self.roles[user_id] == "spy"]

    def civilians_alive(self):
        return [user_id for user_id in self.alive if self.roles[user_id] == "civilian"]


class SpyGameManager:
    def __init__(self):
        self.lobbies = {}
        self.active = {}

    def lobby_for(self, group_id):
        return self.lobbies.get(int(group_id))

    def game_for(self, group_id):
        return self.active.get(int(group_id))

    def voting_game_for_user(self, user_id):
        return next(
            (
                game
                for game in self.active.values()
                if game.vote_accepting
                and int(user_id) in game.alive
                and int(user_id) not in game.ai_players
            ),
            None,
        )

    def create_lobby(self, group_id, host_id, target_count, *, ai_enabled=False):
        if self.lobby_for(group_id) or self.game_for(group_id):
            return None
        lobby = SpyLobby(
            host_id=host_id,
            target_count=target_count,
            ai_enabled=bool(ai_enabled),
        )
        self.lobbies[int(group_id)] = lobby
        return lobby

    def start(self, group_id, game):
        self.lobbies.pop(int(group_id), None)
        self.active[int(group_id)] = game
        game.task = asyncio.create_task(game_run(game))
        return game

    def finish(self, game):
        if self.active.get(game.group_id) is game:
            self.active.pop(game.group_id, None)
        game.status = "finished"


_manager = SpyGameManager()


def get_spy_manager():
    return _manager


def spy_count_for(total):
    return 1 if total <= 6 else 2


def role_victory(game):
    spies = len(game.spies_alive())
    civilians = len(game.civilians_alive())
    if spies == 0:
        return "civilian"
    if spies >= civilians:
        return "spy"
    return None


async def send_group(game, message):
    from src.support.group import group_context_factory

    group = group_context_factory.get_group(game.group_id, self_id=game.self_id)
    await group.send_msg(message)


async def send_private(game, user_id, message):
    try:
        bots = nonebot.get_bots()
    except Exception:
        bots = {}
    bot = bots.get(str(game.self_id)) if bots else None
    if bot is None:
        bot = nonebot.get_bot()
    await bot.send_private_msg(user_id=int(user_id), message=message)


async def set_group_vote_ban(game, enabled):
    from src.support.group import group_context_factory

    try:
        group = group_context_factory.get_group(game.group_id, self_id=game.self_id)
        if enabled:
            await group.whole_ban()
        else:
            await group.release_ban()
    except Exception:
        return


def build_game(group_id, self_id, host_id, target_count, players, *, ai_count=0):
    entries = [
        {'user_id': int(user_id), 'name': str(name), 'is_ai': False}
        for user_id, name in players.items()
    ]
    human_names = {item['name'] for item in entries}
    available_names = [
        name
        for name in AI_PLAYER_NAMES
        if name not in human_names
    ]
    for name in random.sample(available_names, max(0, int(ai_count or 0))):
        entries.append({'user_id': None, 'name': name, 'is_ai': True})
    random.shuffle(entries)
    ordered_players = {}
    ai_players = set()
    ai_number = 0
    for entry in entries:
        if entry['is_ai']:
            ai_number += 1
            user_id = -ai_number
            ai_players.add(user_id)
        else:
            user_id = entry['user_id']
        ordered_players[user_id] = entry['name']
    civilian_word, spy_word = random.choice(WORD_PAIRS)
    if random.random() < 0.5:
        civilian_word, spy_word = spy_word, civilian_word
    all_users = list(ordered_players)
    spies = set(random.sample(all_users, spy_count_for(len(all_users))))
    roles = {
        user_id: "spy" if user_id in spies else "civilian"
        for user_id in all_users
    }
    return SpyGame(
        group_id=int(group_id),
        self_id=str(self_id),
        host_id=int(host_id),
        target_count=int(target_count),
        players=ordered_players,
        roles=roles,
        civilian_word=civilian_word,
        spy_word=spy_word,
        ai_players=ai_players,
    )


def player_list_message(game):
    lines = ["🐆-------玩家列表-------🥷"]
    for user_id in game.players:
        display_name = game.display_name(user_id)
        if user_id in game.revealed_roles:
            display_name += f"（{game.role_label(user_id)}）"
        display_name += " ✅" if user_id in game.alive else " ❌"
        lines.append(display_name)
    return "\n".join(lines)


def format_speech_order(game, order):
    return "📣 本轮描述顺序：\n" + "；\n".join(
        game.display_name(user_id)
        for user_id in order
    )


def _speech_order(game):
    alive = game.alive_in_seat_order()
    if len(alive) <= 1:
        return alive
    direction = random.choice((1, -1))
    start = random.choice(alive)
    stable = game.alive_in_seat_order()
    start_index = stable.index(start)
    ordered = []
    for offset in range(len(stable)):
        candidate = stable[(start_index + direction * offset) % len(stable)]
        if candidate not in ordered:
            ordered.append(candidate)
    return ordered


def parse_vote_submission(game, text):
    plain = str(text or '').strip()
    if plain in {'弃权', '弃票', '跳过', 'SKIP'}:
        return None, "", True
    match = re.fullmatch(r'\s*(?:我投|投票|投)\s*(.+?)\s*', plain, flags=re.S)
    if not match:
        return None, "投票格式：我投 玩家序号/玩家名，或发送“弃权”。", False
    target, error = game.resolve_target(match.group(1))
    return target, error, False


async def collect_speech(game, user_id):
    deadline = asyncio.get_running_loop().time() + SPEECH_SECONDS
    while True:
        remaining = deadline - asyncio.get_running_loop().time()
        if remaining <= 0:
            return None
        try:
            event = await asyncio.wait_for(game.inbox.get(), timeout=remaining)
        except asyncio.TimeoutError:
            return None
        if int(event.user_id) != int(user_id):
            continue
        text = _event_plaintext(event).strip()
        if not text:
            continue
        if text in {"完毕", "结束发言", "跳过"}:
            speech = "过"
        else:
            speech = text[:160]
        return speech


def _decode_ai_json(raw):
    if isinstance(raw, dict):
        return raw
    text = str(raw or '').strip()
    candidates = [text]
    fenced = re.sub(r'^```(?:json)?\s*|\s*```$', '', text, flags=re.I | re.S)
    if fenced != text:
        candidates.append(fenced)
    brace_match = re.search(r'\{.*\}', text, flags=re.S)
    if brace_match:
        candidates.append(brace_match.group(0))
    for candidate in candidates:
        try:
            payload = json.loads(candidate)
        except Exception:
            continue
        if isinstance(payload, dict):
            return payload
    raise ValueError("AI 未返回 JSON 对象")


async def _complete_spy_ai(group_id, messages):
    from .werewolf import _ai_completion

    return await _ai_completion(group_id)(messages)


def _public_spy_state(game, user_id):
    vote_history = []
    for record in game.vote_history[-6:]:
        target = record.get('target')
        vote_history.append({
            'round': record.get('round'),
            'eliminated': game.display_name(target) if target is not None else None,
            'choices': [
                {
                    'voter': game.display_name(int(voter_id)),
                    'target': (
                        None
                        if target_id is None
                        else game.display_name(int(target_id))
                    ),
                }
                for voter_id, target_id in (record.get('votes') or {}).items()
                if int(voter_id) in game.players
                and (target_id is None or int(target_id) in game.players)
            ],
        })
    return {
        'round': game.round_number,
        'you': {
            'seat': game.seats[user_id],
            'name': game.display_name(user_id),
            'word': game.word_for(user_id),
            'role': '卧底' if game.roles[user_id] == 'spy' else '平民',
        },
        'players': [
            {
                'seat': game.seats[item],
                'name': game.display_name(item),
                'alive': item in game.alive,
            }
            for item in game.players
        ],
        'speeches': [
            {
                'round': item['round'],
                'speaker': game.display_name(item['user_id']),
                'text': item['speech'],
            }
            for item in game.public_speeches[-24:]
        ],
        'votes': vote_history,
    }


async def decide_ai_speech(game, user_id):
    state = _public_spy_state(game, user_id)
    persona = AI_PLAYER_PERSONAS.get(
        game.player_name(user_id),
        '自然简洁，直接描述关键词',
    )
    messages = [
        {
            'role': 'system',
            'content': (
                '你是《谁是卧底》中的 AI 玩家。根据自己的私密词和身份，用一两句话描述词语；'
                '不能直接说出私密词，不能承认或声称自己的隐藏身份，不能编造系统未提供的信息。'
                '描述要具体、有辨识度，并避免照抄前文；如果是卧底，要伪装成相近词的普通玩家。'
                f'本局你的固定说话风格是：{persona}。人设只影响措辞和表达重点，'
                '不得增加规则外信息，也不得改变身份、词语和推理依据。'
                '只返回 JSON {"speech":"不超过80字"}。'
            ),
        },
        {
            'role': 'user',
            'content': json.dumps(state, ensure_ascii=False),
        },
    ]
    failure_reason = ''
    for _attempt in range(AI_DECISION_ATTEMPTS):
        request_messages = list(messages)
        if failure_reason:
            request_messages[-1] = {
                'role': 'user',
                'content': json.dumps(
                    {**state, 'failure_reason': failure_reason},
                    ensure_ascii=False,
                ),
            }
        try:
            raw = await _complete_spy_ai(game.group_id, request_messages)
            payload = _decode_ai_json(raw)
            speech = str(payload.get('speech') or '').strip()
        except Exception:
            speech = ''
        if speech and game.word_for(user_id) not in speech:
            return speech[:AI_SPEECH_MAX_CHARS]
        failure_reason = '描述为空、重复私密词或格式无效；请重新给出一句不直接说词的描述。'
    return None


async def decide_ai_vote(game, user_id):
    state = _public_spy_state(game, user_id)
    state['candidates'] = [
        {
            'seat': game.seats[item],
            'name': game.display_name(item),
        }
        for item in game.alive_in_seat_order()
        if item != user_id
    ]
    messages = [
        {
            'role': 'system',
            'content': (
                '你是《谁是卧底》中的 AI 玩家。结合自己的私密词、身份、公开描述和历史票型，'
                '选择最可能的敌对目标。不能投自己或已出局玩家；没有把握可以弃权。'
                '只返回 JSON {"target_seat":整数,"abstain":false}，弃权时返回'
                '{"target_seat":0,"abstain":true}。'
            ),
        },
        {
            'role': 'user',
            'content': json.dumps(state, ensure_ascii=False),
        },
    ]
    failure_reason = ''
    for _attempt in range(AI_DECISION_ATTEMPTS):
        request_messages = list(messages)
        if failure_reason:
            request_messages[-1] = {
                'role': 'user',
                'content': json.dumps(
                    {**state, 'failure_reason': failure_reason},
                    ensure_ascii=False,
                ),
            }
        try:
            raw = await _complete_spy_ai(game.group_id, request_messages)
            payload = _decode_ai_json(raw)
        except Exception:
            failure_reason = '上一次响应不是合法 JSON，请按指定格式重新选择。'
            continue
        if payload.get('abstain') is True:
            return _AI_ABSTAIN
        try:
            seat = int(payload.get('target_seat'))
        except (TypeError, ValueError):
            failure_reason = 'target_seat 必须是合法座位号。'
            continue
        target = next(
            (
                item for item in game.alive_in_seat_order()
                if game.seats[item] == seat and item != user_id
            ),
            None,
        )
        if target is not None:
            return target
        failure_reason = '不能投自己或已出局玩家，请从 candidates 中选择其他座位。'
    return _AI_FAILED


async def speech_round(game):
    game.phase = "speech"
    game.round_number += 1
    await send_group(
        game,
        f"------🔎 第 {game.round_number} 轮 ------",
    )
    await send_group(game, player_list_message(game))
    order = _speech_order(game)
    await send_group(game, format_speech_order(game, order))
    for user_id in order:
        if user_id not in game.alive:
            continue
        await send_group(
            game,
            MessageSegment.text("🎙️") + game.mention(user_id)
            + MessageSegment.text(f" 轮到您描述，{SPEECH_SECONDS} 秒。"),
        )
        if user_id in game.ai_players:
            try:
                speech = await asyncio.wait_for(
                    decide_ai_speech(game, user_id),
                    timeout=SPEECH_SECONDS,
                )
            except Exception:
                speech = None
        else:
            speech = await collect_speech(game, user_id)
        if speech is None:
            game.public_speeches.append({
                'round': game.round_number,
                'user_id': user_id,
                'speech': '（描述超时）',
            })
            await send_group(game, f"⏰ {game.display_name(user_id)} 描述超时。")
        else:
            game.public_speeches.append({
                'round': game.round_number,
                'user_id': user_id,
                'speech': speech,
            })
            await send_group(game, f"{game.display_name(user_id)}：{speech}")


def vote_target_from_text(game, text):
    target, error, abstained = parse_vote_submission(game, text)
    if abstained:
        return None, ""
    return target, error


def _format_vote_tally(game, ordered, choices, eliminated=None):
    lines = ["🗳️ 今日投票票型", ""]
    valid_votes = {
        user_id: target
        for user_id, target in choices.items()
        if target not in (None, _AI_ABSTAIN)
    }
    counts = Counter(valid_votes.values())
    for target, count in sorted(
        counts.items(),
        key=lambda item: (-item[1], game.seats[item[0]]),
    ):
        voters = [
            user_id
            for user_id in sorted(valid_votes, key=game.seats.get)
            if valid_votes[user_id] == target
        ]
        lines.append(f"🎯【{count}票】{game.display_name(target)}")
        lines.append(
            "👥 投票人："
            + "、".join(game.display_name(user_id) for user_id in voters)
        )
        lines.append("")
    abstained = [
        user_id for user_id in ordered
        if choices.get(user_id) is None
    ]
    if abstained:
        lines.extend([
            "🚫【弃权】",
            "👥 投票人：" + "、".join(
                game.display_name(user_id) for user_id in abstained
            ),
            "",
        ])
    not_voted = [
        user_id for user_id in ordered
        if user_id not in choices
    ]
    if not_voted:
        lines.extend([
            "⏳【未投票】",
            "👥 投票人：" + "、".join(
                game.display_name(user_id) for user_id in not_voted
            ),
            "",
        ])
    if eliminated is not None:
        lines.append(f"⚔️ {game.display_name(eliminated)}已被放逐")
        lines.append(f"身份：{game.role_label(eliminated)}")
    elif counts and len([
        target for target, count in counts.items()
        if count == max(counts.values())
    ]) > 1:
        lines.append("⚖️ 平票，本轮无人被放逐")
    else:
        lines.append("⚖️ 无人获得有效票，本轮无人被放逐")
    return "\n".join(lines).rstrip()


async def _notify_vote_deadline(game, ordered):
    if VOTE_SECONDS <= 10:
        return
    await asyncio.sleep(VOTE_SECONDS - 10)
    if not game.vote_accepting:
        return
    for user_id in ordered:
        if user_id in game.ai_players or user_id not in game.alive:
            continue
        try:
            await send_private(
                game,
                user_id,
                "⏳ 投票时间仅剩10秒，请私聊完成投票。",
            )
        except Exception:
            continue


async def vote_round(game):
    game.phase = "vote"
    game.vote_choices = {}
    game.vote_wakeup.clear()
    game.vote_accepting = True
    ordered = game.alive_in_seat_order()
    await set_group_vote_ban(game, True)
    await send_group(
        game,
        f"🗳️ 第 {game.round_number} 轮投票开始\n"
        f"请在{VOTE_SECONDS}秒内私聊回复：\n"
        "- 我投 玩家序号/玩家名\n"
        "- 弃权\n\n"
        "投票期间群内禁言，结束后统一公布票型。",
    )
    for user_id in ordered:
        if user_id not in game.ai_players:
            try:
                await send_private(
                    game,
                    user_id,
                    f"🗳️ 第 {game.round_number} 轮投票已开始\n"
                    "请私聊回复：\n"
                    "- 我投 玩家序号/玩家名\n"
                    "- 弃权\n"
                    f"{VOTE_SECONDS}秒未投视为未投票。",
                )
            except Exception:
                continue

    async def collect_ai_vote(user_id):
        try:
            target = await decide_ai_vote(game, user_id)
        except Exception:
            target = _AI_FAILED
        if game.vote_accepting and target is not _AI_FAILED:
            game.vote_choices[user_id] = None if target is _AI_ABSTAIN else target
        game.vote_wakeup.set()

    ai_tasks = [
        asyncio.create_task(collect_ai_vote(user_id))
        for user_id in ordered
        if user_id in game.ai_players
    ]
    deadline_task = asyncio.create_task(_notify_vote_deadline(game, ordered))
    deadline = asyncio.get_running_loop().time() + VOTE_SECONDS
    try:
        while True:
            all_humans_voted = all(
                user_id in game.vote_choices
                for user_id in ordered
                if user_id not in game.ai_players
            )
            all_ai_done = all(task.done() for task in ai_tasks)
            if len(game.vote_choices) >= len(ordered):
                break
            if all_humans_voted and all_ai_done:
                break
            remaining = deadline - asyncio.get_running_loop().time()
            if remaining <= 0:
                break
            game.vote_wakeup.clear()
            if len(game.vote_choices) >= len(ordered):
                break
            if all(
                user_id in game.vote_choices
                for user_id in ordered
                if user_id not in game.ai_players
            ) and all(task.done() for task in ai_tasks):
                break
            try:
                await asyncio.wait_for(game.vote_wakeup.wait(), timeout=remaining)
            except asyncio.TimeoutError:
                break
    finally:
        game.vote_accepting = False
        for task in [*ai_tasks, deadline_task]:
            task.cancel()
        await asyncio.gather(*ai_tasks, deadline_task, return_exceptions=True)
        await set_group_vote_ban(game, False)

    counts = Counter(
        target
        for target in game.vote_choices.values()
        if target not in (None, _AI_ABSTAIN)
    )
    eliminated = None
    votes = game.vote_choices
    if counts:
        highest = max(counts.values())
        top = [user_id for user_id, count in counts.items() if count == highest]
        if len(top) == 1:
            eliminated = top[0]
            game.alive.remove(eliminated)
            game.revealed_roles.add(eliminated)
    game.vote_history.append({
        'round': game.round_number,
        'target': eliminated,
        'votes': {
            str(user_id): target
            for user_id, target in votes.items()
        },
    })
    await send_group(game, _format_vote_tally(game, ordered, votes, eliminated))
    return eliminated


async def finish_with_winner(game, winner):
    game.phase = "finished"
    game.vote_accepting = False
    await set_group_vote_ban(game, False)
    winners = [
        user_id for user_id in game.players
        if game.roles[user_id] == winner
    ]
    winner_name = "平民阵营" if winner == "civilian" else "卧底阵营"
    winner_lines = []
    loser_lines = []
    winner_set = set(winners)
    for user_id in game.players:
        line = (
            f"{game.display_name(user_id)}"
            f"（{game.role_label(user_id)}｜词为「{game.word_for(user_id)}」）"
        )
        if user_id in winner_set:
            winner_lines.append(line)
        else:
            loser_lines.append(line)
    for user_id in winners:
        if user_id in game.ai_players:
            continue
        award_game_win(
            bot_id=game.self_id,
            group_id=game.group_id,
            user_id=user_id,
            game="who_is_spy",
            event_id=game.event_id,
        )
    achievement_unlocks = []
    for user_id in game.players:
        if user_id in game.ai_players:
            continue
        won = user_id in winners
        specific_ids = []
        if won and game.roles[user_id] == 'spy':
            specific_ids.append('spy_win_as_spy')
        if won and game.roles[user_id] == 'civilian':
            specific_ids.append('spy_win_as_civilian')
        achievement_unlocks.extend(record_game_result(
            int(user_id),
            'who_is_spy',
            won=won,
            game_id=game.event_id,
            group_id=game.group_id,
            specific_achievement_ids=specific_ids,
        ))
    settlement = (
        "📈 游戏结算：\n\n"
        "😼 胜利者：\n"
        + "\n".join(winner_lines)
        + "\n\n😿 失败者：\n"
        + "\n".join(loser_lines)
    )
    if achievement_unlocks:
        settlement += "\n\n" + format_new_achievements(
            achievement_unlocks,
            {
                user_id: game.display_name(user_id)
                for user_id in game.players
            },
        )
    await send_group(
        game,
        f"🎉 {winner_name}获胜。",
    )
    await send_group(game, settlement)


async def game_run(game):
    try:
        await game.started_event.wait()
        while game.status == "running":
            await speech_round(game)
            winner = role_victory(game)
            if winner:
                await finish_with_winner(game, winner)
                return
            await vote_round(game)
            if len(game.vote_history) >= 2 and all(row["target"] is None for row in game.vote_history[-2:]):
                game.phase = "finished"
                game.vote_accepting = False
                await set_group_vote_ban(game, False)
                revealed = "\n".join(f"{game.display_name(uid)}（{game.role_label(uid)}｜{game.word_for(uid)}）"
                                     for uid in game.players)
                await send_group(game, "连续两轮无人出局，本局平局，不发胜利奖励。\n" + revealed)
                return
            winner = role_victory(game)
            if winner:
                await finish_with_winner(game, winner)
                return
    except asyncio.CancelledError:
        await set_group_vote_ban(game, False)
        await send_group(game, "🛑 本局谁是卧底已结束。")
        raise
    except Exception as exc:
        await set_group_vote_ban(game, False)
        await send_group(game, f"谁是卧底异常结束：{type(exc).__name__}")
    finally:
        game.vote_accepting = False
        get_spy_manager().finish(game)


class _SpyStartInput(BaseModel):
    player_count: Optional[Literal[4, 5, 6, 7, 8, 9, 10]] = None
    ai_enabled: Optional[bool] = None


class WhoIsSpyService(BaseService):
    service_type = Services.WhoIsSpy
    service_toggle_name = "卧底游戏"
    default_config = {"enabled": False}
    enabled = config_property("enabled")

    @staticmethod
    def _display_name(event):
        sender = getattr(event, "sender", None)
        return str(
            getattr(sender, "card", "")
            or getattr(sender, "nickname", "")
            or event.user_id
        )

    @service_action(cmd="谁是卧底", need_arg=True, desc="交互创建 4～10 人谁是卧底房间")
    @check_enabled
    async def start_who_is_spy(
        self,
        event: GroupMessageEvent,
        arg: Message = None,
    ):
        text = arg.extract_plain_text().strip() if arg is not None else ''
        player_count, ai_enabled, error = parse_spy_start_params(text)
        if error:
            await self.group.send_msg(f'❌ {error}')
            return
        if player_count is None:
            await self.group.send_msg(
                f'请选择谁是卧底人数（{MIN_PLAYERS}～{MAX_PLAYERS}），'
                '也可以同时回复“人数 AI”。'
            )
            response = await wait_for_scoped(
                30,
                self_id=getattr(event, "self_id", 0),
                group_id=event.group_id,
                user_id=event.user_id,
            )
            if not response:
                await self.group.send_msg('❌ 未选择人数，已取消开局。')
                return
            selected_count, selected_ai, error = parse_spy_start_params(response)
            if error or selected_count is None:
                await self.group.send_msg(
                    f'❌ {error or "请选择有效人数"}，已取消开局。'
                )
                return
            player_count = selected_count
            if selected_ai is not None:
                ai_enabled = selected_ai
        if ai_enabled is None:
            await self.group.send_msg(
                '是否启用 AI 候补？\n1.启用\n2.关闭\n'
                '10秒未选择则关闭，AI只补缺位。'
            )
            response = await wait_for_scoped(
                10,
                self_id=getattr(event, "self_id", 0),
                group_id=event.group_id,
                user_id=event.user_id,
            )
            if not response:
                ai_enabled = False
            else:
                selected_count, selected_ai, error = parse_spy_start_params(response)
                if error or selected_count is not None or selected_ai is None:
                    await self.group.send_msg(
                        f'❌ {error or "请回复1启用或2关闭"}，已取消开局。'
                    )
                    return
                ai_enabled = selected_ai
        return await self._create_spy_lobby(event, player_count, bool(ai_enabled))

    async def _create_spy_lobby(self, event, player_count, ai_enabled):
        lobby = get_spy_manager().create_lobby(
            event.group_id,
            event.user_id,
            int(player_count),
            ai_enabled=ai_enabled,
        )
        if lobby is None:
            await self.group.send_msg("本群已有谁是卧底房间或对局。")
            return
        await self.group.send_msg(
            f"🕵️ 谁是卧底房间已创建，目标 {lobby.target_count} 人，"
            f"AI候补：{'开启' if lobby.ai_enabled else '关闭'}。\n"
            "可说“算我一个”报名，发起者说“开始吧”开局。实际候补每名 2 积分，开局前由发起者确认。"
        )
        return True

    @service_action(cmd="报名卧底", desc="加入谁是卧底房间")
    @check_enabled
    async def join_spy(self, event: GroupMessageEvent):
        manager = get_spy_manager()
        lobby = manager.lobby_for(event.group_id)
        if lobby is None:
            await self.group.send_msg("本群当前没有报名中的谁是卧底房间。")
            return
        if event.user_id in lobby.players:
            await self.group.send_msg("你已报名。")
            return
        if len(lobby.players) >= lobby.target_count:
            await self.group.send_msg("房间已满。")
            return
        try:
            await nonebot.get_bot().send_private_msg(
                user_id=event.user_id,
                message="报名成功。游戏开始后词语会通过私聊发送。",
            )
        except Exception:
            await self.group.send_msg("无法给你发送私聊，请先添加雪豹为好友。")
            return
        lobby.players[event.user_id] = self._display_name(event)
        await self.group.send_msg(
            f"✅ {lobby.players[event.user_id]} 已报名（{len(lobby.players)}/{lobby.target_count}）。"
        )

    @service_action(cmd="开始卧底", desc="发起者开始谁是卧底")
    @check_enabled
    async def begin_spy(self, event: GroupMessageEvent):
        manager = get_spy_manager()
        lobby = manager.lobby_for(event.group_id)
        if lobby is None:
            await self.group.send_msg("本群没有报名中的谁是卧底房间。")
            return
        if event.user_id != lobby.host_id:
            await self.group.send_msg("只有发起者可以开始游戏。")
            return
        if not lobby.players:
            await self.group.send_msg("至少需要一名真人玩家报名后才能开局。")
            return
        if len(lobby.players) < MIN_PLAYERS:
            if not lobby.ai_enabled:
                await self.group.send_msg(f"至少需要 {MIN_PLAYERS} 名玩家。")
                return
        if len(lobby.players) < lobby.target_count and not lobby.ai_enabled:
            await self.group.send_msg(
                f"当前 {len(lobby.players)}/{lobby.target_count} 人，请满员后再开始。"
            )
            return
        ai_count = max(0, lobby.target_count - len(lobby.players)) if lobby.ai_enabled else 0
        if ai_count:
            from src.support.authorization import payment
            snapshot = (lobby.target_count, tuple(lobby.players), lobby.ai_enabled)
            if not await payment(self.group, event, "谁是卧底开局", ai_count * 2,
                                 f"{lobby.target_count} 人局，真人 {len(lobby.players)} 人，AI 候补 {ai_count} 名，每名 2 积分"):
                return
            if manager.lobby_for(event.group_id) is not lobby or snapshot != (lobby.target_count, tuple(lobby.players), lobby.ai_enabled):
                await self.group.send_msg("报名已变化，请重新发起开局，未扣费。")
                return
        game = build_game(
            event.group_id,
            event.self_id,
            lobby.host_id,
            lobby.target_count,
            lobby.players,
            ai_count=ai_count,
        )
        for user_id in game.players:
            if user_id in game.ai_players:
                continue
            try:
                await send_private(
                    game,
                    user_id,
                    f"你是{game.display_name(user_id)}，"
                    f"身份为{game.role_label(user_id)}。\n"
                    f"你的词是「{game.word_for(user_id)}」。不要直接说出词语。",
                )
            except Exception:
                manager.lobbies.pop(event.group_id, None)
                await self.group.send_msg(
                    f"无法向 {game.display_name(user_id)} 发送私聊，本局未开始。"
                )
                return
        if game.ai_players:
            required_points = len(game.ai_players) * 2
            charge_key = f"who_is_spy_ai:{event.group_id}:{lobby.host_id}:{lobby.event_id}"
            allowed, balance, _already_applied = self.group.db.apply_points_cost(
                user_id=lobby.host_id,
                cost_points=required_points,
                reason="who_is_spy_ai_assistance",
                ref_type="who_is_spy",
                ref_id=lobby.event_id,
                idempotency_key=charge_key,
            )
            if not allowed:
                manager.lobbies.pop(event.group_id, None)
                await self.group.send_msg(
                    format_points_insufficient_message(
                        required_points=required_points,
                        current_balance=balance,
                        action_label=f"谁是卧底 AI 候补（{len(game.ai_players)} 名）",
                    )
                )
                return
        await self.group.send_msg(
            f"🕵️ 谁是卧底开始，共 {len(game.players)} 人，"
            f"{len(game.spies_alive())} 名卧底。\n"
            "平民找出全部卧底；卧底存活到人数不少于平民时获胜。\n"
            "身份词已私聊发送。"
        )
        await self.group.send_msg(player_list_message(game))
        try:
            manager.start(event.group_id, game)
        except Exception:
            if game.ai_players:
                self.group.db.refund_points_cost(
                    user_id=lobby.host_id,
                    idempotency_key=f"who_is_spy_ai:{event.group_id}:{lobby.host_id}:{lobby.event_id}",
                )
            raise
        game.started_event.set()

    @service_action(cmd="结束卧底", desc="发起者结束当前谁是卧底")
    @check_enabled
    async def stop_spy(self, event: GroupMessageEvent):
        manager = get_spy_manager()
        lobby = manager.lobby_for(event.group_id)
        if lobby is not None and event.user_id == lobby.host_id:
            manager.lobbies.pop(event.group_id, None)
            await self.group.send_msg("报名已取消。")
            return
        game = manager.game_for(event.group_id)
        if game is None:
            await self.group.send_msg("本群当前没有谁是卧底。")
            return
        if event.user_id != game.host_id:
            await self.group.send_msg("只有发起者可以结束游戏。")
            return
        if game.task:
            game.task.cancel()

    @service_message(desc="接收谁是卧底发言和投票", priority=0, block=False)
    async def handle_spy_message(self, event: GroupMessageEvent, matcher: Matcher = None):
        game = get_spy_manager().game_for(event.group_id)
        if game is None or event.user_id not in game.players:
            return
        text = _event_plaintext(event).strip()
        if text in {"结束卧底", "报名卧底", "开始卧底", "谁是卧底"}:
            return
        if matcher is not None:
            matcher.stop_propagation()
        if game.phase == "vote":
            if _looks_like_spy_vote(text):
                await self.group.send_msg(
                    "🗳️ 投票请私聊雪豹，群内只公布最终票型。"
                )
            return
        await game.inbox.put(event)

    @service_message(desc="兼容谁是卧底裸命令", priority=1, block=False)
    async def handle_bare_spy_command(self, event: GroupMessageEvent):
        text = _event_plaintext(event).strip()
        actions = {"谁是卧底": "start_who_is_spy", "报名卧底": "join_spy", "开始卧底": "begin_spy", "结束卧底": "stop_spy"}
        if get_spy_manager().lobby_for(event.group_id):
            actions.update({"算我一个": "join_spy", "我也参加": "join_spy", "开始吧": "begin_spy", "取消房间": "stop_spy"})
        if text in actions:
            from .registry import run_service
            from nonebot.matcher import current_matcher
            matcher = current_matcher.get(None)
            if matcher:
                matcher.stop_propagation()
            await run_service(group_id=event.group_id, service_enum=self.service_type, action=actions[text], event=event, arg=Message())

    @ai_tool(
        name="start_who_is_spy",
        category="who_is_spy",
        input_model=_SpyStartInput,
        desc=(
            "用户明确要在群里开始谁是卧底时调用。已给出的人数或 AI 候补设置直接使用，"
            "缺失的参数由程序继续询问，不要替用户补全。"
            "规则为平民/卧底两方、无白板、私聊投票；"
            "默认无 AI 候补；用户明确要 AI 候补时传 ai_enabled=true，"
            "AI 只补缺位，每名实际入局 AI 候补 2 积分。"
            "创建房间后仍需群友发送“报名卧底”，发起者发送“开始卧底”。"
        ),
    )
    async def start_spy_core(
        self,
        user_id: int,
        group_id: int,
        player_count: Optional[int] = None,
        self_id: int = 0,
        message_id: int = 0,
        message: str = "",
        ai_enabled: Optional[bool] = None,
        _tool_context=None,
        **kwargs,
    ):
        event = (_tool_context or {}).get("event")
        if event is None:
            event = GroupMessageEvent(
                time=0,
                self_id=int(self_id),
                post_type="message",
                message_type="group",
                sub_type="normal",
                user_id=int(user_id),
                group_id=int(group_id),
                message_id=int(message_id),
                message=Message(message),
                raw_message=message,
                font=0,
                sender={"user_id": int(user_id)},
            )
        parts = []
        if player_count is not None:
            parts.append(str(player_count))
        if ai_enabled is not None:
            parts.append('AI' if ai_enabled else '关闭')
        created = await self.start_who_is_spy(event, Message(' '.join(parts)))
        return {
            "success": bool(created),
            "message": "谁是卧底房间已创建，尚未开局。" if created else "本次未新建房间。",
            "terminal": True,
        }


def _looks_like_spy_vote(text):
    return bool(re.match(
        r'^\s*(?:我投|投票|投|弃权|弃票|跳过|SKIP)',
        str(text or ''),
        flags=re.I,
    ))


def _is_spy_private_vote_event(event):
    if not isinstance(event, PrivateMessageEvent):
        return False
    game = get_spy_manager().voting_game_for_user(event.user_id)
    if game is None:
        return False
    text = _event_plaintext(event)
    if not _looks_like_spy_vote(text):
        return False
    try:
        from .private_votes import has_active_private_vote, parse_private_vote_message

        governance_phrase = re.match(
            r"^\s*(?:投票|表决|我投票给)\s*(?:\d{5,12}\s+)?\d+\s*$",
            text,
        )
        if (
            has_active_private_vote()
            and governance_phrase
            and parse_private_vote_message(text) is not None
        ):
            return False
    except Exception:
        pass
    return True


async def handle_private_spy_vote(event: PrivateMessageEvent):
    game = get_spy_manager().voting_game_for_user(event.user_id)
    if game is None:
        return
    target, error, abstained = parse_vote_submission(game, _event_plaintext(event))
    try:
        bots = nonebot.get_bots()
    except Exception:
        bots = {}
    bot = bots.get(str(event.self_id)) if bots else None
    if bot is None:
        try:
            bot = nonebot.get_bot()
        except Exception:
            return
    if event.user_id in game.vote_choices:
        await bot.send_private_msg(
            user_id=int(event.user_id),
            message="你本轮已经完成投票，不能修改。",
        )
        return
    if error:
        await bot.send_private_msg(user_id=int(event.user_id), message=f"❌ {error}")
        return
    game.vote_choices[int(event.user_id)] = None if abstained else target
    game.vote_wakeup.set()
    if abstained:
        message = "✅ 已记录：本轮弃权"
    else:
        message = f"✅ 已记录：你投给 {game.display_name(target)}"
    await bot.send_private_msg(user_id=int(event.user_id), message=message)


_private_registered = False


def activate_owned_vendor():
    global _private_registered
    if _private_registered:
        return
    matcher = on_message(
        rule=Rule(_is_spy_private_vote_event),
        priority=0,
        block=True,
    )

    @matcher.handle()
    async def _(event: PrivateMessageEvent):
        await handle_private_spy_vote(event)

    _private_registered = True


__all__ = [
    "SpyGame",
    "SpyGameManager",
    "WhoIsSpyService",
    "build_game",
    "get_spy_manager",
    "role_victory",
    "spy_count_for",
]
