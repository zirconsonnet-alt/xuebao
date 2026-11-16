"""由群消息驱动的有限对话窗口与近期上下文，不运行定时模型巡查。"""

import asyncio
from collections import deque
from datetime import datetime
import time
import re
import json

from src.support.timezone import BOT_TIMEZONE
from .message_utils import build_message_record
from .message_references import is_image_question, reply_message_id


WINDOW_SECONDS = 90
WINDOW_MESSAGES = 20
WINDOW_REQUESTS = 4
INTERJECT_SECONDS = 30 * 60
INTERJECT_MESSAGES = 30
INTERJECT_DAILY_LIMIT = 12
FRAGMENT_SECONDS = 8
RECENT_LIMIT = 40


class ConversationState:
    def __init__(self, db, self_id, *, clock=time.time):
        self.db, self.self_id, self.clock = db, int(self_id), clock
        self.lock = asyncio.Lock()
        self.recent = deque(self._load('recent', []), maxlen=RECENT_LIMIT)
        self.tasks = deque(self._load('tasks', []), maxlen=12)
        self.seen_ids = deque(self._load('seen_ids', [item['message_id'] for item in self.recent if item.get('message_id')]), maxlen=1024)
        self.seen = set(self.seen_ids)
        self.finished = deque(self._load('finished', []), maxlen=100)
        self.free = self._load('interject', {})
        self.free.setdefault('last_check', self.clock())
        self.free.setdefault('messages', 0)
        self.free.setdefault('attempts', 0)
        self.free.setdefault('day', self.day())
        # 窗口和待处理队列不恢复，避免重启使已经结束的对话复活。
        self.window = None
        self.latest_by_user = {}
        self.next_order = max((item.get('order', 0) for item in self.recent), default=0) + 1

    def _key(self, key):
        return f'{self.self_id}:{key}'

    def _load(self, key, default):
        value = self.db.get_service_state_entry('ai', 'conversation', self._key(key))
        return value if isinstance(value, type(default)) else default

    def save(self, key, value):
        self.db.upsert_service_state_entry('ai', 'conversation', self._key(key), value)

    def day(self):
        return datetime.fromtimestamp(self.clock(), BOT_TIMEZONE).date().isoformat()

    def observe(self, event, *, effective=True):
        mid, uid = int(getattr(event, 'message_id', 0) or 0), int(event.user_id)
        if not mid or mid in self.seen or uid == self.self_id:
            return None
        now = self.clock()
        media = build_message_record(event.get_message())
        at = [int(segment.data['qq']) for segment in event.get_message() if segment.type == 'at' and str(segment.data.get('qq', '')).isdigit()]
        sender = getattr(event, 'sender', None)
        record = dict(message_id=mid, user_id=uid, time=now, order=self.next_order,
                      text=str(media.get('text') or '')[:1800],
                      name=str(getattr(sender, 'card', '') or getattr(sender, 'nickname', '') or uid),
                      reply_id=reply_message_id(event), at=at,
                      images=media.get('image_urls', [])[:3], videos=media.get('video_urls', [])[:1],
                      effective=effective)
        self.next_order += 1
        previous = self.recent[-1] if self.recent else None
        fragment = previous is not None and previous['user_id'] == uid and now - previous['time'] <= FRAGMENT_SECONDS and previous.get('effective') and effective
        self.recent.append(record)
        self.seen_ids.append(mid)
        self.seen = set(self.seen_ids)
        self.latest_by_user[uid] = mid
        if effective and not fragment:
            self.free['messages'] += 1
            if self.window:
                self.window['messages'] += 1
        self.save('recent', list(self.recent))
        self.save('seen_ids', list(self.seen_ids))
        self.save('interject', self.free)
        return record

    def summon(self, user_id, message_id):
        current = self.active_window()
        participants = set(current['participants']) if current else set()
        participants.add(int(user_id))
        self.window = dict(until=self.clock() + WINDOW_SECONDS, messages=0,
                           remaining=WINDOW_REQUESTS, participants=participants,
                           root_id=int(message_id), last_reply=self.clock())

    def active_window(self):
        window = self.window
        if window and (self.clock() >= window['until'] or window['messages'] >= WINDOW_MESSAGES):
            self.window = None
        return self.window

    def window_candidate(self, record):
        window = self.active_window()
        if not window or window['remaining'] <= 0 or not record.get('effective'):
            return False
        if any(uid != self.self_id for uid in record['at']):
            return False
        if record['reply_id'] and not self.is_bot_message(record['reply_id']):
            return False
        # 只判断当前参与者的接话；其他成员引用雪豹时走明确召唤。
        related = is_image_question(record['text']) or bool(re.search(r'那|所以|还|再|刚才|上面|这个|那个|这张|那首|为什么|怎么|接着|继续|呢|吗|不对|错了|你|[?？]', record['text']))
        return related and record['user_id'] in window['participants'] and self.clock() - window['last_reply'] <= WINDOW_SECONDS

    def is_bot_message(self, message_id):
        return any(int(task.get('response_id') or 0) == int(message_id) for task in self.tasks)

    def reserve_interjection(self):
        if self.free['day'] != self.day():
            self.free.update(day=self.day(), attempts=0)
        if self.active_window() or self.free['attempts'] >= INTERJECT_DAILY_LIMIT:
            return False
        if self.clock() - self.free['last_check'] < INTERJECT_SECONDS or self.free['messages'] < INTERJECT_MESSAGES:
            return False
        self.free.update(last_check=self.clock(), messages=0, attempts=self.free['attempts'] + 1)
        self.save('interject', self.free)
        return True

    def snapshot(self, record, *, limit=10):
        """当前消息 / 引用优先，少量相关背景；返回独立副本。"""
        candidates = [dict(item) for item in self.recent if item.get('order', 0) <= record['order']]
        related = [item for item in candidates if item['user_id'] == record['user_id'] or item['message_id'] == record.get('reply_id')]
        selected = {item['message_id']: item for item in candidates[-4:] + related[-6:]}
        return sorted(selected.values(), key=lambda item: item['time'])[-limit:]

    def fragments(self, record):
        messages = []
        for item in reversed([item for item in self.recent if item.get('order', 0) <= record['order']]):
            if item['user_id'] != record['user_id'] or record['time'] - item['time'] > FRAGMENT_SECONDS or not item.get('effective'):
                break
            if item['message_id'] in self.finished:
                break
            messages.append(item['text'])
        return '\n'.join(reversed(messages)) or record['text']

    def can_send(self, target_id, *, since=None):
        target = next((item for item in self.recent if item['message_id'] == target_id), None)
        if not target or target['user_id'] == self.self_id or self.clock() - target['time'] > 180:
            return False
        baseline = since if isinstance(since, dict) else target
        newer = [item['text'] for item in self.recent if item.get('order', 0) > baseline.get('order', 0)]
        return not any(word in text for text in newer for word in ('换个话题', '不聊了', '不用回复', '不用了', '到此为止'))

    def complete(self, record, *, reply='', response_id=None, tool_results=None, sent=False):
        self.finished.append(record['message_id'])
        task = dict(message_id=record['message_id'], user_id=record['user_id'], time=self.clock(),
                    response_id=response_id, reply=str(reply)[:1600], delivered=bool(sent),
                    request_text=record['text'][:1000], tools=_bounded_data(tool_results or []))
        self.tasks.append(task)
        self.save('tasks', list(self.tasks))
        self.save('finished', list(self.finished))
        if self.window and sent:
            self.window['last_reply'] = self.clock()


_states = {}


def _bounded_data(value, depth=0):
    if depth > 7:
        return None
    if isinstance(value, str):
        return value[:2400]
    if isinstance(value, dict):
        return {str(key): _bounded_data(item, depth + 1) for key, item in list(value.items())[:24]}
    if isinstance(value, (list, tuple)):
        return [_bounded_data(item, depth + 1) for item in value[:12]]
    if value is None or isinstance(value, (int, float, bool)):
        return value
    return str(value)[:2400]


def get_conversation_state(group, self_id):
    key = (int(self_id), int(group.group_id))
    if key not in _states:
        _states[key] = ConversationState(group.db, self_id)
    return _states[key]
