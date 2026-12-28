"""由群消息驱动的有限对话窗口、近期上下文与待回应话题候选。"""

import asyncio
from collections import deque
from datetime import datetime
import re
import time
import json

from src.support.timezone import BOT_TIMEZONE
from .message_utils import build_message_record
from .message_references import reply_message_id


WINDOW_SECONDS = 90
WINDOW_MESSAGES = 20
WINDOW_REQUESTS = 4
INTERJECT_SECONDS = 30 * 60
INTERJECT_WAIT = 120
INTERJECT_CANDIDATE_GRACE = 120
INTERJECT_CANDIDATE_TTL = INTERJECT_WAIT + INTERJECT_CANDIDATE_GRACE
INTERJECT_DAILY_LIMIT = 12
FRAGMENT_SECONDS = 8
RECENT_LIMIT = 40
RECENT_CONTEXT_MESSAGES = 20
RECENT_CONTEXT_TOKEN_BUDGET = 3000
COLLECTION_IDLE_SECONDS = 1.0
COLLECTION_MAX_SECONDS = 2.0
CHAT_ROUND_LIMIT = 3
CHAT_ROUND_WINDOW_SECONDS = 10.0
ORDINARY_SEND_WINDOW_SECONDS = 10.0
ORDINARY_SEND_LIMITS = {'user': 3, 'group': 6, 'account': 12}
ORDINARY_SEGMENT_INTERVAL_SECONDS = 1.5

_ordinary_send_history = {'user': {}, 'group': {}, 'account': {}}
_ordinary_last_send = {'group': {}, 'account': {}}
_ordinary_pause = {'account': {}}
_ordinary_backoff = {'account': {}}


def _explicit_retry_after_seconds(value):
    if isinstance(value, (int, float)):
        return float(value) if float(value) > 0 else None
    text = str(value or '')
    if not text:
        return None
    patterns = (
        r'retry[-_\s]*after\s*[:=]?\s*(\d+(?:\.\d+)?)',
        r'(?:wait|等待)\s*[:：]?\s*(\d+(?:\.\d+)?)\s*(?:s|sec(?:onds?)?|秒)',
        r'(\d+(?:\.\d+)?)\s*(?:s|sec(?:onds?)?|秒)\s*(?:后|再)',
    )
    for pattern in patterns:
        match = re.search(pattern, text, flags=re.I)
        if not match:
            continue
        try:
            seconds = float(match.group(1))
        except (TypeError, ValueError):
            continue
        if seconds > 0:
            return int(seconds) if seconds.is_integer() else seconds
    return None


class ConversationState:
    def __init__(self, db, self_id, *, clock=time.time, group_id=0):
        self.db, self.self_id, self.clock = db, int(self_id), clock
        self.group_id = int(group_id or 0)
        self.lock = asyncio.Lock()
        self.recent = deque(self._load('recent', []), maxlen=RECENT_LIMIT)
        self.tasks = deque(self._load('tasks', []), maxlen=12)
        self.seen_ids = deque(self._load('seen_ids', [item['message_id'] for item in self.recent if item.get('message_id')]), maxlen=1024)
        self.seen = set(self.seen_ids)
        self.finished = deque(self._load('finished', []), maxlen=100)
        self.free = self._load('interject', {})
        self.free.pop('messages', None)
        self.free.setdefault('last_check', self.clock() - INTERJECT_SECONDS)
        self.pending_interjections = {}
        self.interjection_tasks = set()
        self.paused = self._load('paused', {})
        self.free.setdefault('attempts', 0)
        self.free.setdefault('day', self.day())
        # 窗口和待处理队列不恢复，避免重启使已经结束的对话复活。
        self.window = None
        self.latest_by_user = {}
        self.next_order = max((item.get('order', 0) for item in self.recent), default=0) + 1
        self.chat_rounds = {}
        self.collection_batches = {}
        self.pending_collections = {}
        self.processing_ordinary = {}
        self.math24 = None
        self._interjection_recovery_task = None
        self.interject_candidates = self._load_interjection_candidates()
        self.interjection_recovery_needed = bool(self.interject_candidates)
        self._active_task_ids = {}

    def _key(self, key):
        return f'{self.self_id}:{key}'

    def _load(self, key, default):
        value = self.db.get_service_state_entry('ai', 'conversation', self._key(key))
        return value if isinstance(value, type(default)) else default

    def save(self, key, value):
        if key == "recent":
            value = [dict(row, images=[], videos=[], image_count=len(row.get("images") or []) or row.get("image_count", 0))
                     for row in value]
        elif key == "interject":
            value = dict(value)
            value.pop('messages', None)
        self.db.upsert_service_state_entry('ai', 'conversation', self._key(key), value)

    def _load_interjection_candidates(self):
        raw = self._load('interject_candidates', {})
        if not isinstance(raw, dict):
            return {}
        now = self.clock()
        restored = {}
        for key, candidate in raw.items():
            if not isinstance(candidate, dict):
                continue
            try:
                user_id = int(candidate.get('user_id') or key)
                message_id = int(candidate.get('message_id') or 0)
                due_at = float(candidate.get('due_at') or 0)
                expires_at = float(candidate.get('expires_at') or 0)
            except (TypeError, ValueError):
                continue
            status = str(candidate.get('status') or 'waiting')
            if not user_id or not message_id or due_at <= 0 or expires_at <= due_at:
                continue
            if status not in {'waiting', 'ready'} or now >= expires_at:
                continue
            record = self.record(message_id)
            if not record or not self.unanswered(record):
                continue
            normalized = dict(candidate)
            normalized.update(
                user_id=user_id,
                message_id=message_id,
                due_at=due_at,
                expires_at=expires_at,
                status='ready' if now >= due_at else status,
            )
            restored[str(user_id)] = normalized
        if raw and restored != raw:
            self.save('interject_candidates', restored)
        return restored

    def record(self, message_id):
        target = int(message_id or 0)
        if not target:
            return None
        return next((item for item in self.recent if int(item.get('message_id') or 0) == target), None)

    def _cancel_interjection_timer(self, user_id):
        timer = self.pending_interjections.pop(int(user_id), None)
        if timer is not None:
            timer.cancel()

    def queue_interjection_candidate(self, record, *, task_id=None):
        if not record or not self.unanswered(record):
            return None
        user_id = int(record['user_id'])
        now = self.clock()
        due_at = now + INTERJECT_WAIT
        candidate = {
            'message_id': int(record['message_id']),
            'user_id': user_id,
            'order': int(record.get('order') or 0),
            'time': float(record.get('time') or now),
            'due_at': due_at,
            'expires_at': due_at + INTERJECT_CANDIDATE_GRACE,
            'status': 'waiting',
            'task_id': str(task_id or ''),
        }
        self._cancel_interjection_timer(user_id)
        self.interject_candidates[str(user_id)] = candidate
        self.save('interject_candidates', self.interject_candidates)
        self.interjection_recovery_needed = False
        return dict(candidate)

    def interjection_candidate(self, user_id, *, message_id=None):
        candidate = self.interject_candidates.get(str(int(user_id)))
        if not isinstance(candidate, dict):
            return None
        if message_id is not None and int(candidate.get('message_id') or 0) != int(message_id):
            return None
        return candidate

    def interjection_candidate_active(self, record, *, allow_checking=False, require_due=False):
        candidate = self.interjection_candidate(record['user_id'], message_id=record['message_id'])
        if not candidate:
            return False
        allowed = {'waiting', 'ready'}
        if allow_checking:
            allowed.add('checking')
        if candidate.get('status') not in allowed:
            return False
        now = self.clock()
        if now >= float(candidate.get('expires_at') or 0):
            return False
        if require_due and now < float(candidate.get('due_at') or 0):
            return False
        return True

    def resolve_interjection_candidate(self, user_id, *, message_id=None):
        key = str(int(user_id))
        candidate = self.interject_candidates.get(key)
        if not candidate:
            return False
        if message_id is not None and int(candidate.get('message_id') or 0) != int(message_id):
            return False
        self.interject_candidates.pop(key, None)
        self._cancel_interjection_timer(user_id)
        self.save('interject_candidates', self.interject_candidates)
        return True

    def restore_interjection_candidates(self):
        now = self.clock()
        changed = False
        valid = []
        for key, candidate in list(self.interject_candidates.items()):
            if not isinstance(candidate, dict):
                self.interject_candidates.pop(key, None)
                changed = True
                continue
            try:
                due_at = float(candidate.get('due_at') or 0)
                expires_at = float(candidate.get('expires_at') or 0)
                record = self.record(candidate.get('message_id'))
            except (TypeError, ValueError):
                due_at = expires_at = 0
                record = None
            if (
                candidate.get('status') not in {'waiting', 'ready'}
                or not record
                or due_at <= 0
                or expires_at <= due_at
                or now >= expires_at
                or not self.unanswered(record)
            ):
                self.interject_candidates.pop(key, None)
                try:
                    user_id = int(candidate.get('user_id') or key)
                except (TypeError, ValueError):
                    user_id = 0
                if user_id:
                    self._cancel_interjection_timer(user_id)
                changed = True
                continue
            normalized_status = 'ready' if now >= due_at else 'waiting'
            if candidate.get('status') != normalized_status:
                candidate['status'] = normalized_status
                changed = True
            valid.append(dict(candidate))
        if changed:
            self.save('interject_candidates', self.interject_candidates)
        self.interjection_recovery_needed = bool(self.interject_candidates)
        return sorted(valid, key=lambda item: (float(item.get('due_at') or 0), int(item.get('order') or 0)))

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
        images = [seg for seg in event.get_message() if seg.type == "image"]
        sticker = bool(images) and all(str(seg.data.get("subType", seg.data.get("sub_type"))) == "1" for seg in images)
        record = dict(message_id=mid, user_id=uid, time=now, order=self.next_order,
                      text=str(media.get('text') or '')[:1800],
                      name=str(getattr(sender, 'card', '') or getattr(sender, 'nickname', '') or uid),
                      reply_id=reply_message_id(event), at=at,
                      images=media.get('image_urls', []), videos=media.get('video_urls', [])[:1],
                      effective=effective, sticker=sticker)
        self.next_order += 1
        previous = self.recent[-1] if self.recent else None
        fragment = previous is not None and previous['user_id'] == uid and now - previous['time'] <= FRAGMENT_SECONDS and previous.get('effective') and effective
        self.recent.append(record)
        self.seen_ids.append(mid)
        self.seen = set(self.seen_ids)
        self.latest_by_user[uid] = mid
        if effective and not fragment:
            if self.window:
                self.window['messages'] += 1
        self._reconcile_interjection_candidates(record)
        self.save('recent', list(self.recent))
        self.save('seen_ids', list(self.seen_ids))
        return record

    def _reconcile_interjection_candidates(self, record):
        if not self.interject_candidates:
            return
        changed = False
        for key, candidate in list(self.interject_candidates.items()):
            user_id = int(candidate.get('user_id') or 0)
            message_id = int(candidate.get('message_id') or 0)
            if (
                user_id == int(record.get('user_id') or 0)
                or int(record.get('reply_id') or 0) == message_id
                or user_id in {int(value) for value in record.get('at') or ()}
            ):
                self.interject_candidates.pop(key, None)
                self._cancel_interjection_timer(user_id)
                changed = True
        if changed:
            self.save('interject_candidates', self.interject_candidates)

    def clear_media(self, message_id):
        """未点名的图片只留归属和数量，明确需要识图时再按消息 ID 读取。"""
        target_id = int(message_id)
        changed = False
        for item in self.recent:
            if int(item.get('message_id') or 0) == target_id:
                if item['images']:
                    item['image_count'] = len(item['images'])
                item['images'] = []
                item['videos'] = []
                changed = True
                break
        if changed:
            self.save('recent', list(self.recent))

    def stop_chat(self, user_id):
        self.paused[str(user_id)] = self.clock() + 600
        self.save('paused', self.paused)
        window = self.active_window()
        if window:
            window['participants'].discard(int(user_id))
            (window.get('direct_participants') or set()).discard(int(user_id))
            if not window['participants']:
                self.window = None
        self.resolve_interjection_candidate(user_id)

    def unanswered(self, record):
        if (self.active_window() or not record.get('text') or record.get('at') or record.get('reply_id')
                or self.paused.get(str(record['user_id']), 0) > self.clock()
                or not self.can_send(record['message_id'])):
            return False
        for item in self.recent:
            if item['order'] <= record['order']:
                continue
            if (item['reply_id'] == record['message_id'] or record['user_id'] in item.get('at', ())
                    or item['user_id'] == record['user_id']):
                return False
        return True

    def summon(self, user_id, message_id, *, direct=True):
        if self.paused.pop(str(user_id), None):
            self.save('paused', self.paused)
        self.resolve_interjection_candidate(user_id)
        current = self.active_window()
        participants = set(current['participants']) if current else set()
        direct_participants = set(current.get('direct_participants') or ()) if current else set()
        participants.add(int(user_id))
        if direct:
            direct_participants.add(int(user_id))
        self.window = dict(until=self.clock() + WINDOW_SECONDS, messages=0,
                           remaining=WINDOW_REQUESTS, participants=participants,
                           direct_participants=direct_participants,
                           root_id=int(message_id), last_reply=self.clock())

    def window_is_direct(self, user_id):
        window = self.active_window()
        return bool(window and int(user_id) in (window.get('direct_participants') or ()))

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
        # 互动窗口内不做本地话题预筛，是否值得回复交给模型判断。
        return (
            record['user_id'] in window['participants']
            and self.clock() - window['last_reply'] <= WINDOW_SECONDS
        )

    def is_bot_message(self, message_id):
        return any(
            int(task.get('response_id') or 0) == int(message_id)
            or int(message_id) in {int(value) for value in task.get('response_ids', [])}
            for task in self.tasks
        )

    def reserve_interjection(self, record=None):
        record = record or (self.recent[-1] if self.recent else None)
        if not record:
            return False
        now = self.clock()
        candidate = self.interjection_candidate(record['user_id'], message_id=record['message_id'])
        if candidate:
            if (
                candidate.get('status') not in {'waiting', 'ready'}
                or now < float(candidate.get('due_at') or 0)
                or now >= float(candidate.get('expires_at') or 0)
            ):
                return False
        elif not (INTERJECT_WAIT <= now - record['time'] < INTERJECT_CANDIDATE_TTL):
            return False
        if not self.unanswered(record):
            return False
        if self.free['day'] != self.day():
            self.free.update(day=self.day(), attempts=0)
        if self.active_window() or self.free['attempts'] >= INTERJECT_DAILY_LIMIT:
            return False
        if now - self.free['last_check'] < INTERJECT_SECONDS:
            return False
        self.free.update(last_check=now, attempts=self.free['attempts'] + 1)
        self.save('interject', self.free)
        if candidate:
            candidate.update(status='checking', checked_at=now)
            self.save('interject_candidates', self.interject_candidates)
        return True

    @staticmethod
    def estimate_tokens(item):
        text = str(item.get('text') or '')
        cjk = sum(1 for char in text if '\u4e00' <= char <= '\u9fff')
        non_cjk = len(text) - cjk
        media = len(item.get('images') or []) + len(item.get('videos') or [])
        return max(1, cjk + (non_cjk + 3) // 4 + media * 20)

    def snapshot(
        self,
        record,
        *,
        limit=RECENT_CONTEXT_MESSAGES,
        max_tokens=RECENT_CONTEXT_TOKEN_BUDGET,
    ):
        """按完整消息从近到远选取默认背景，不静默突破条数或 token 预算。"""
        candidates = [dict(item) for item in self.recent if item.get('order', 0) <= record['order']]
        selected = []
        used_tokens = 0
        for item in reversed(candidates):
            if len(selected) >= max(0, int(limit or 0)):
                break
            item_tokens = self.estimate_tokens(item)
            if selected and used_tokens + item_tokens > max(0, int(max_tokens or 0)):
                break
            selected.append(item)
            used_tokens += item_tokens
        return list(reversed(selected))

    def fragments(self, record):
        if record.get('source_message_ids'):
            return record.get('text') or ''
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
        if (
            not target
            or target['message_id'] in self.finished
            or target['user_id'] == self.self_id
        ):
            return False
        baseline = since if isinstance(since, dict) else target
        newer = [item['text'] for item in self.recent if item.get('order', 0) > baseline.get('order', 0)]
        return not any(word in text for text in newer for word in ('换个话题', '不聊了', '不用回复', '不用了', '到此为止'))

    def complete_media(self, *, message_id, user_id, request, kind, reply, response_id):
        if not message_id or not user_id:
            return
        original = next((item for item in reversed(self.recent)
                         if item['message_id'] == message_id and item['user_id'] == user_id), None)
        text = request or (original or {}).get('text') or kind + '请求'
        record = dict(message_id=message_id, user_id=user_id, text=text, media_kind=kind)
        existing_task = self.task_for_message_id(message_id, user_id=user_id)
        active_task_id = self._active_task_ids.pop(int(message_id or 0), "")
        self.complete(
            record,
            reply=reply,
            response_id=response_id,
            sent=True,
            task_id=(
                active_task_id
                or (self.ensure_task_task_id(existing_task) if existing_task else None)
            ),
        )
        # 后台媒体完成只重新打开后续对话窗口，不是用户主动点名交流，不计互动成就。
        self.summon(user_id, message_id, direct=False)

    def recent_media(self, record):
        # 完成时间与请求时间可能相差很久，旧任务只在明确引用时带回。
        return [task for task in self.tasks if task.get('media_kind') and (
            (record.get('reply_id') and record['reply_id'] == task.get('response_id'))
            or (task['user_id'] == record['user_id'] and 0 <= record['time'] - task['time'] <= 180)
        )]

    def ensure_task_task_id(self, task):
        if not isinstance(task, dict):
            return ""
        task_id = str(task.get('task_id') or '').strip()
        if task_id:
            return task_id
        message_id = int(task.get('message_id') or 0)
        if not message_id:
            source_ids = task.get('source_message_ids') or []
            message_id = int(source_ids[-1] or 0) if source_ids else 0
        if not message_id:
            return ""
        from .model_requests import task_id_for_message

        task_id = str(task_id_for_message(
            "chat",
            self_id=self.self_id,
            group_id=self.group_id,
            user_id=task.get('user_id') or 0,
            message_id=message_id,
        ) or "")
        if task_id:
            task['task_id'] = task_id
            self.save('tasks', list(self.tasks))
        return task_id

    def task_for_message_id(self, message_id, *, user_id=None):
        target = int(message_id or 0)
        if not target:
            return None
        for task in reversed(self.tasks):
            if user_id not in (None, "") and int(task.get('user_id') or 0) != int(user_id):
                continue
            source_ids = {int(value or 0) for value in task.get('source_message_ids') or ()}
            if int(task.get('message_id') or 0) == target or target in source_ids:
                self.ensure_task_task_id(task)
                return task
        return None

    def task_id_for_message_id(self, message_id, *, user_id=None):
        task = self.task_for_message_id(message_id, user_id=user_id)
        return self.ensure_task_task_id(task) if task else ""

    def task_for_response_id(self, response_id, *, user_id=None):
        target = int(response_id or 0)
        if not target:
            return None
        for task in reversed(self.tasks):
            if user_id not in (None, "") and int(task.get('user_id') or 0) != int(user_id):
                continue
            response_ids = {
                int(value or 0)
                for value in [task.get('response_id'), *(task.get('response_ids') or ())]
            }
            if target in response_ids:
                self.ensure_task_task_id(task)
                return task
        return None

    def task_id_for_response(self, response_id, *, user_id=None):
        task = self.task_for_response_id(response_id, user_id=user_id)
        return self.ensure_task_task_id(task) if task else ""

    def original_requirement_for_task_id(self, task_id):
        target = str(task_id or "")
        if not target:
            return ""
        for task in self.tasks:
            if str(task.get('task_id') or '') == target:
                original = str(
                    task.get('original_requirement')
                    or task.get('request_text')
                    or ''
                ).strip()
                if original:
                    return original[:1000]
        return ""

    def bind_active_task_id(self, message_id, task_id, *, source_message_ids=None):
        resolved = str(task_id or "").strip()
        if not resolved:
            return
        for value in [message_id, *(source_message_ids or [])]:
            try:
                target = int(value or 0)
            except (TypeError, ValueError):
                continue
            if target:
                self._active_task_ids[target] = resolved

    def complete(
        self,
        record,
        *,
        reply='',
        response_id=None,
        response_ids=None,
        replied_message_ids=None,
        tool_results=None,
        sent=False,
        task_id=None,
    ):
        source_ids = list(record.get('source_message_ids') or [record['message_id']])
        replied_ids = [
            int(value) for value in (replied_message_ids or [])
            if str(value or '').lstrip('-').isdigit()
        ]
        for source_id in {*source_ids, *replied_ids}:
            self.finished.append(source_id)
            candidate = next(
                (
                    item for item in self.interject_candidates.values()
                    if int(item.get('message_id') or 0) == int(source_id)
                ),
                None,
            )
            if candidate:
                self.resolve_interjection_candidate(candidate.get('user_id'), message_id=source_id)
        resolved_task_id = str(task_id or record.get('task_id') or '').strip()
        if not resolved_task_id:
            from .model_requests import task_id_for_message

            resolved_task_id = str(task_id_for_message(
                "chat",
                self_id=self.self_id,
                group_id=self.group_id,
                user_id=record.get('user_id') or 0,
                message_id=record.get('message_id') or 0,
            ) or "")
        original_requirement = str(record.get('original_requirement') or '').strip()
        if not original_requirement and resolved_task_id:
            original_requirement = self.original_requirement_for_task_id(resolved_task_id)
        task = dict(message_id=record['message_id'], user_id=record['user_id'], time=self.clock(),
                    response_id=response_id, response_ids=list(response_ids or []),
                    reply=str(reply)[:1600], delivered=bool(sent),
                    source_message_ids=source_ids,
                    replied_message_ids=replied_ids,
                    request_text=record['text'][:1000], tools=_tool_receipts(tool_results or []))
        if resolved_task_id:
            task['task_id'] = resolved_task_id
        original_requirement = original_requirement or str(record.get('text') or '').strip()
        if original_requirement:
            task['original_requirement'] = original_requirement[:1000]
        if record.get('media_kind'):
            task['media_kind'] = record['media_kind']
        if record.get('goal'):
            task['goal'] = record['goal'][:800]
        self.tasks.append(task)
        self.save('tasks', list(self.tasks))
        self.save('finished', list(self.finished))
        active_ids = {int(record.get('message_id') or 0)}
        for value in source_ids:
            try:
                active_ids.add(int(value or 0))
            except (TypeError, ValueError):
                continue
        for active_id in active_ids:
            self._active_task_ids.pop(active_id, None)
        if self.window and sent:
            self.window['last_reply'] = self.clock()
        if sent and record.get('message_id'):
            try:
                from .group_state import mark_media_description_delivered

                mark_media_description_delivered(
                    self.db,
                    self.self_id,
                    record.get('message_id'),
                    response_id=response_id,
                )
            except Exception:
                pass

    def reserve_chat_round(self, user_id):
        now = self.clock()
        starts = self.chat_rounds.setdefault(int(user_id), [])
        starts[:] = [value for value in starts if now - value < CHAT_ROUND_WINDOW_SECONDS]
        if len(starts) >= CHAT_ROUND_LIMIT:
            return False
        starts.append(now)
        return True

    def begin_ordinary_processing(self, user_id):
        token = object()
        self.processing_ordinary[int(user_id)] = {
            'event': asyncio.Event(),
            'token': token,
        }
        return token

    def finish_ordinary_processing(self, user_id, token=None):
        user_id = int(user_id)
        current = self.processing_ordinary.get(user_id)
        if current is None:
            return
        if token is not None and current.get('token') is not token:
            return
        current['event'].set()
        if user_id not in self.pending_collections:
            self.processing_ordinary.pop(user_id, None)

    def _merged_collection_record(self, ids, fallback):
        selected = set(ids)
        records = [dict(item) for item in self.recent if item['message_id'] in selected]
        records.sort(key=lambda item: item.get('order', 0))
        return self._merge_collection_records(records or [fallback])

    async def collect_ordinary(self, record):
        user_id = int(record['user_id'])
        pending = self.pending_collections.get(user_id)
        if pending is not None:
            pending['ids'].append(record['message_id'])
            return {'limited': False, 'follower': True, 'record': None}
        if user_id in self.processing_ordinary:
            if not self.reserve_chat_round(user_id):
                return {'limited': True, 'follower': False, 'record': None}
            pending = {
                'started': self.clock(),
                'ids': [record['message_id']],
            }
            self.pending_collections[user_id] = pending
            while True:
                current = self.processing_ordinary.get(user_id)
                if current is None or current['event'].is_set():
                    break
                await current['event'].wait()
            pending = self.pending_collections.pop(user_id, None) or pending
            token = self.begin_ordinary_processing(user_id)
            return {
                'limited': False,
                'follower': False,
                'record': self._merged_collection_record(pending['ids'], record),
                'ordinary_turn_token': token,
            }
        batch = self.collection_batches.get(user_id)
        leader = batch is None
        if leader:
            if not self.reserve_chat_round(user_id):
                return {'limited': True, 'follower': False, 'record': None}
            batch = {
                'started': self.clock(),
                'last': self.clock(),
                'ids': [],
                'event': asyncio.Event(),
            }
            self.collection_batches[user_id] = batch
        batch['ids'].append(record['message_id'])
        batch['last'] = self.clock()
        batch['event'].set()
        if not leader:
            return {'limited': False, 'follower': True, 'record': None}
        try:
            while True:
                elapsed = self.clock() - batch['started']
                remaining = COLLECTION_MAX_SECONDS - elapsed
                if remaining <= 0:
                    break
                batch['event'].clear()
                try:
                    await asyncio.wait_for(
                        batch['event'].wait(),
                        timeout=min(COLLECTION_IDLE_SECONDS, remaining),
                    )
                except asyncio.TimeoutError:
                    break
        finally:
            self.collection_batches.pop(user_id, None)
        merged = self._merged_collection_record(batch['ids'], record)
        token = self.begin_ordinary_processing(user_id)
        return {
            'limited': False,
            'follower': False,
            'record': merged,
            'ordinary_turn_token': token,
        }

    @staticmethod
    def _merge_collection_records(records):
        latest = dict(records[-1])
        source_ids = [item['message_id'] for item in records]
        latest['source_message_ids'] = source_ids
        latest['text'] = '\n'.join(str(item.get('text') or '') for item in records if item.get('text'))
        latest['images'] = [url for item in records for url in item.get('images', [])]
        latest['videos'] = [url for item in records for url in item.get('videos', [])]
        latest['at'] = sorted({uid for item in records for uid in item.get('at', [])})
        latest['name'] = records[0].get('name') or latest.get('name')
        return latest

    def can_start_ordinary_reply(self, user_id, group_id=None):
        now = self.clock()
        group_id = int(group_id or 0)
        if now < float(_ordinary_pause['account'].get(str(self.self_id), 0) or 0):
            return False
        keys = {
            'user': f'{self.self_id}:{group_id}:{int(user_id)}',
            'group': f'{self.self_id}:{group_id}',
            'account': str(self.self_id),
        }
        for scope, key in keys.items():
            history = _ordinary_send_history[scope].setdefault(key, deque())
            while history and now - history[0] >= ORDINARY_SEND_WINDOW_SECONDS:
                history.popleft()
            if len(history) >= ORDINARY_SEND_LIMITS[scope]:
                return False
        return True

    def ordinary_message_capacity(self, user_id, group_id=None, desired=3):
        if not self.can_start_ordinary_reply(user_id, group_id):
            return 0
        now = self.clock()
        group_id = int(group_id or 0)
        keys = {
            'user': f'{self.self_id}:{group_id}:{int(user_id)}',
            'group': f'{self.self_id}:{group_id}',
            'account': str(self.self_id),
        }
        remaining = max(1, int(desired or 1))
        for scope, key in keys.items():
            history = _ordinary_send_history[scope].setdefault(key, deque())
            while history and now - history[0] >= ORDINARY_SEND_WINDOW_SECONDS:
                history.popleft()
            remaining = min(
                remaining,
                max(0, ORDINARY_SEND_LIMITS[scope] - len(history)),
            )
        return remaining

    async def wait_ordinary_send_gap(self, group_id=None):
        now = self.clock()
        group_id = int(group_id or 0)
        last_values = [
            _ordinary_last_send['group'].get(f'{self.self_id}:{group_id}', 0),
            _ordinary_last_send['account'].get(str(self.self_id), 0),
        ]
        wait_for = max(0.0, ORDINARY_SEGMENT_INTERVAL_SECONDS - (now - max(last_values)))
        if wait_for > 0:
            await asyncio.sleep(wait_for)

    def record_ordinary_delivery(self, user_id, group_id=None, count=1):
        now = self.clock()
        keys = {
            'user': f'{self.self_id}:{int(group_id or 0)}:{int(user_id)}',
            'group': f'{self.self_id}:{int(group_id or 0)}',
            'account': str(self.self_id),
        }
        for _ in range(max(0, int(count))):
            for scope, key in keys.items():
                _ordinary_send_history[scope].setdefault(key, deque()).append(now)
        _ordinary_last_send['group'][keys['group']] = now
        _ordinary_last_send['account'][keys['account']] = now
        _ordinary_backoff['account'][keys['account']] = 0
        _ordinary_pause['account'][keys['account']] = 0

    def note_ordinary_rate_limit(self, message=None, *, wait_seconds=None):
        key = str(self.self_id)
        explicit_wait = _explicit_retry_after_seconds(
            wait_seconds if wait_seconds is not None else message,
        )
        if explicit_wait is not None:
            _ordinary_pause['account'][key] = self.clock() + explicit_wait
            return explicit_wait
        step = int(_ordinary_backoff['account'].get(key, 0) or 0)
        delay = (30, 60, 120, 240, 300)[min(step, 4)]
        _ordinary_pause['account'][key] = self.clock() + delay
        _ordinary_backoff['account'][key] = step + 1
        return delay


_states = {}


def _tool_receipts(tools):
    # 原始参数、记忆、签名地址和业务内部错误不进入持久化的会话历史。
    records = []
    for tool in tools[:16]:
        result = tool.get("result") or {}
        row = {key: result[key] for key in (
            "success", "delivered", "pending", "answered", "points_refunded",
            "refund_failed", "not_submitted", "step_complete"
        ) if isinstance(result.get(key), (bool, int))}
        row["delivery"] = [
            {key: entry[key] for key in ("kind", "message_id", "media", "has_text") if key in entry}
            for entry in (result.get("delivery") or [])[:16] if isinstance(entry, dict)
        ]
        if tool.get("name") == "multincm_get_song_url" and row.get("delivered"):
            data = result.get("data")
            if isinstance(data, dict):
                row["data"] = {k: str(data[k])[:200] for k in ("name", "artists", "id") if data.get(k)}
        records.append({"name": tool.get("name"), "result": row})
    return records


def get_conversation_state(group, self_id):
    key = (int(self_id), int(group.group_id))
    if key not in _states:
        _states[key] = ConversationState(group.db, self_id, group_id=group.group_id)
    state = _states[key]
    if state.interjection_recovery_needed:
        try:
            loop = asyncio.get_running_loop()
        except RuntimeError:
            loop = None
        existing = getattr(state, '_interjection_recovery_task', None)
        if loop is not None and (existing is None or existing.done()):
            from .conversation_runtime import recover_pending_interjections

            task = loop.create_task(recover_pending_interjections(group, state))
            state._interjection_recovery_task = task
            task.add_done_callback(
                lambda done, current=state: setattr(current, '_interjection_recovery_task', None)
                if getattr(current, '_interjection_recovery_task', None) is done else None
            )
    return state


async def restore_persisted_interjections(bot, manager, group_ids):
    from src.support.core import Services
    from .assistant import get_ai_assistant_manager
    from .conversation_runtime import resume_pending_interjections

    self_id = getattr(bot, "self_id", None)
    assistant_manager = get_ai_assistant_manager()
    restored = 0
    for group_id in group_ids:
        try:
            group = manager.get_group(int(group_id), self_id=self_id)
            if getattr(group, "db", None) is None:
                continue
            key = (int(self_id), int(group_id))
            state = _states.get(key)
            if state is None:
                state = ConversationState(
                    group.db,
                    self_id,
                    group_id=int(group_id),
                )
                _states[key] = state
            if not state.interjection_recovery_needed:
                continue
            service = await manager.get_service(
                int(group_id),
                Services.AI,
                self_id=self_id,
            )
            assistant = assistant_manager.get_group_server(
                int(group_id),
                self_id=self_id,
            )
            bind_runtime_bot = getattr(assistant, "_bind_runtime_bot", None)
            if callable(bind_runtime_bot):
                bind_runtime_bot(bot)
            restored += int(resume_pending_interjections(service, assistant, state) or 0)
        except Exception as exc:
            print(f"[主动接话] 群 {group_id} 恢复失败: {type(exc).__name__}")
    return restored


def reset_ordinary_rate_limits():
    """仅用于测试或进程内显式重置，避免不同群上下文共享测试残留。"""
    for scope in _ordinary_send_history.values():
        scope.clear()
    for scope in _ordinary_last_send.values():
        scope.clear()
    for scope in _ordinary_pause.values():
        scope.clear()
    for scope in _ordinary_backoff.values():
        scope.clear()
