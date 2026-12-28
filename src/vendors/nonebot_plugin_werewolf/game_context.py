"""狼人杀 AI 的权威事件仓库与上下文快照。"""

import json
import re
from collections import Counter
from dataclasses import dataclass

from .enum import Kind, Phase, Role
from .player import CIRCLED_SEAT_NUMBERS
from .role_catalog import ROLE_CATALOG


@dataclass(slots=True)
class GameEvent:
    event_id: int
    channel: str
    kind: str
    text: str
    phase: str | None
    round_id: int
    speaker: str | None

    def as_dict(self):
        return {
            'event_id': self.event_id,
            'channel': self.channel,
            'kind': self.kind,
            'text': self.text,
            'phase': self.phase,
            'round_id': self.round_id,
            'speaker': self.speaker,
        }


class GameContext:
    """所有 AI 共享的公开事实和每位 AI 独立的可见消息。"""

    MAX_HISTORY = 240
    MAX_MESSAGE_CHARS = 1000
    PUBLIC_CONTEXT_CHARS = 1200
    PRIVATE_CONTEXT_CHARS = 1800
    PHASE_CONTEXT_CHARS = {
        Phase.BEFORE_ELECTION: {'public': 900, 'private': 900},
        Phase.ELECTION: {'public': 900, 'private': 900},
        Phase.NIGHT: {'public': 900, 'private': 1400},
        Phase.DAWN: {'public': 1200, 'private': 1200},
        Phase.MORNING: {'public': 1200, 'private': 900},
        Phase.DAY: {'public': 1600, 'private': 700},
        Phase.DUSK: {'public': 1000, 'private': 1000},
    }
    PHASE_SUMMARY_LIMITS = {
        Phase.BEFORE_ELECTION: 0,
        Phase.ELECTION: 0,
        Phase.NIGHT: 3,
        Phase.DAWN: 2,
        Phase.MORNING: 3,
        Phase.DAY: 4,
        Phase.DUSK: 3,
    }

    def __init__(self):
        self.players = {}
        self.messages = {}
        self.actions = {}
        self.guides = {}
        self.public_role_proofs = {}
        self.public_action_facts = []
        self.vote_results = []
        self.public_claims = []
        self._event_sequence = 0
        self._claim_sequence = 0
        self._round_sequence = 0

    def register(self, player, guide):
        self.players[player.id] = player
        self.messages[player.id] = []
        self.actions[player.id] = []
        self.guides[player.id] = guide

    def _remember(self, player_id, channel, message, kind=None, phase=None, speaker=None):
        messages = self.messages[player_id]
        self._event_sequence += 1
        event = GameEvent(
            event_id=self._event_sequence,
            channel=channel,
            kind=kind or channel,
            text=str(message)[:self.MAX_MESSAGE_CHARS],
            phase=phase.value if isinstance(phase, Phase) else phase,
            round_id=self._round_sequence,
            speaker=speaker,
        )
        messages.append(event.as_dict())
        if len(messages) > self.MAX_HISTORY:
            index = next(
                (
                    i for i, item in enumerate(messages)
                    if item['channel'] == 'public'
                ),
                None,
            )
            if index is None:
                index = next(
                    (
                        i for i, item in enumerate(messages)
                        if item.get('kind') not in {
                            'private_result', 'wolf_action',
                        }
                    ),
                    0,
                )
            messages.pop(index)

    def observe_private(self, player_id, message, kind='private', phase=None):
        if kind == 'private':
            text = str(message)
            if text.startswith((
                '🔮', '🔯', '🧪', '💰', '🔪',
                '⏭️ 您的队友', '您的队友',
            )):
                kind = 'private_result'
            elif text.startswith('⏭️'):
                kind = 'private'
        self._remember(player_id, 'private', message, kind, phase)

    def observe_public(self, message, phase=None, manager=None):
        text = str(message or '')
        speaker = self._resolve_public_speaker(text, manager)
        if re.search(r'------.*第\d+天', text):
            self._round_sequence += 1
        proof = self._extract_public_role_proof(text)
        if proof is not None:
            name, role = proof
            self.public_role_proofs[name] = role
        action_fact = self._extract_public_action_fact(text)
        if action_fact is not None:
            self.public_action_facts.append(action_fact)
        claims = self._extract_public_claims(text, phase, manager)
        for claim in claims:
            if claim not in self.public_claims[-4:]:
                self.public_claims.append(claim)
        self.public_claims = self.public_claims[-32:]
        if speaker is not None and claims:
            kind = 'public_claim'
        elif speaker is not None:
            kind = 'public_speech'
        else:
            kind = self.public_kind(text)
        for player_id in self.messages:
            self._remember(
                player_id,
                'public',
                text,
                kind,
                phase,
                speaker=speaker,
            )

    def _resolve_public_speaker(self, message, manager=None):
        match = re.match(r'^(?P<name>[^：\n]{1,40})：', str(message or ''))
        if not match:
            return None
        speaker_text = match.group('name').strip()
        roster = (
            list(manager.all_players)
            if manager is not None
            else list(self.players.values())
        )
        player = next(
            (
                item for item in roster
                if (
                    item.name == speaker_text
                    or getattr(item, 'display_name', '') == speaker_text
                    or self._normalize_display_name(item.name)
                    == self._normalize_display_name(speaker_text)
                )
            ),
            None,
        )
        return player.name if player is not None else speaker_text

    @staticmethod
    def _normalize_display_name(value):
        text = str(value or '').strip()
        if text and text[0] in CIRCLED_SEAT_NUMBERS:
            text = text[1:].lstrip()
        text = re.sub(r'^\d+\s*(?:号|[.．、])\s*', '', text)
        return text.lstrip('🤖👤').strip()

    @staticmethod
    def _normalize_phase(value):
        if isinstance(value, Phase):
            return value.value
        text = str(value or '').strip()
        if not text:
            return ''
        for phase in Phase:
            if text == phase.value or text.casefold() == phase.name.casefold():
                return phase.value
        return text

    def record_action(
        self,
        player_id,
        phase,
        command,
        status,
        detail='',
        outcome='',
        visibility='',
        action_type='',
        target_name='',
    ):
        action = {
            'event_id': self._event_sequence,
            'phase': phase.value,
            'round_id': self._round_sequence,
            'command': str(command)[:300],
            'action_type': str(action_type)[:80],
            'target_name': str(target_name)[:80],
            'status': status,
            'detail': str(detail)[:500],
            'outcome': str(outcome)[:80],
            'visibility': visibility,
        }
        self.actions.setdefault(player_id, []).append(action)
        self.actions[player_id] = self.actions[player_id][-24:]

    def record_vote_result(self, target, voters, round_id=None):
        """记录一次已结算的放逐结果，供赛后归纳使用。"""
        if target is None:
            return
        result = {
            'round_id': (
                self._round_sequence
                if round_id is None
                else int(round_id)
            ),
            'target': str(getattr(target, 'name', '')),
            'target_seat': int(getattr(target, 'seat', 0) or 0),
            'voters': [
                str(getattr(voter, 'name', ''))
                for voter in voters
                if getattr(voter, 'name', '')
            ],
            'eliminated': True,
        }
        self.vote_results.append(result)
        self.vote_results = self.vote_results[-64:]

    @staticmethod
    def _role_from_text(text):
        aliases = (
            (Role.WHITE_WOLF, ('猎豹人之王', '白狼王')),
            (Role.WEREWOLF, ('猎豹人', '狼人')),
            (Role.SEER, ('训豹师', '预言家')),
            (Role.WITCH, ('乌云盖雪', '女巫')),
            (Role.RIDER, ('黑豹(骑士)', '骑士')),
            (Role.HUNTER, ('牢大(猎人)', '猎人')),
            (Role.NERD, ('傻豹(白痴)', '白痴')),
            (Role.GUARD, ('守卫',)),
            (Role.EXPLORER, ('寻宝士',)),
            (Role.VILLAGER, ('雪豹(村民)', '雪豹村民', '村民', '平民')),
        )
        for role, names in aliases:
            if any(name in text for name in names):
                return role
        return None

    @staticmethod
    def _claim_result(text):
        lowered = str(text or '')
        candidates = []
        for token in ('不是狼人', '非狼人', '雪豹阵营好人', '金水', '好人'):
            index = lowered.find(token)
            if index >= 0:
                candidates.append((index, 'good'))
        for token in ('猎豹人阵营', '查杀', '猎豹人', '狼人', '坏人'):
            index = lowered.find(token)
            if index >= 0:
                candidates.append((index, 'wolf'))
        return min(candidates, default=(0, ''))[1]

    def _extract_public_claims(self, message, phase=None, manager=None):
        match = re.match(
            r'^(?P<speaker>[^：\n]{1,40})：(?P<speech>.+)$',
            str(message or '').strip(),
            re.S,
        )
        if not match:
            return []
        speaker_text = match.group('speaker').strip()
        roster = (
            list(manager.all_players)
            if manager is not None
            else list(self.players.values())
        )
        speaker = next(
            (
                item for item in roster
                if (
                    item.name == speaker_text
                    or getattr(item, 'display_name', '') == speaker_text
                    or self._normalize_display_name(item.name)
                    == self._normalize_display_name(speaker_text)
                )
            ),
            None,
        )
        if speaker is None:
            return []

        speech = match.group('speech').strip()
        explicit_role = None
        role_match = re.search(
            r'我(?:是|就是|跳(?:一个|一手)?|认|底牌是|的身份是)\s*'
            r'(?:真正的)?'
            r'(?P<role>猎豹人之王|白狼王|猎豹人|狼人|训豹师|预言家|乌云盖雪|女巫|'
            r'黑豹\(骑士\)|骑士|牢大\(猎人\)|猎人|傻豹\(白痴\)|白痴|守卫|寻宝士|'
            r'雪豹\(村民\)|雪豹村民|村民|平民)',
            speech,
        )
        if role_match:
            explicit_role = self._role_from_text(role_match.group('role'))

        prediction_match = re.search(
            r'(?:我(?:昨晚|昨夜|昨日|首夜|第一晚|今晚|昨天)?|首夜|昨晚|昨夜|昨日|第一晚|本人)'
            r'\s*(?:查验|验(?:了|过)?|查(?:了|过)?)\s*(?:(?P<seat>\d+)\s*号?\s*)?',
            speech,
        )
        target = None
        result = ''
        if prediction_match:
            tail = speech[prediction_match.end():]
            seat = (
                int(prediction_match.group('seat'))
                if prediction_match.group('seat')
                else None
            )
            target_scope = re.split(r'[，,。；;\n]', tail, maxsplit=1)[0]
            names = sorted(
                (item.name for item in roster),
                key=len,
                reverse=True,
            )
            target_name = next(
                (
                    name for name in names
                    if name in target_scope
                    or self._normalize_display_name(name) in target_scope
                ),
                '',
            )
            if seat is not None or target_name:
                target = {
                    'seat': seat,
                    'name': target_name,
                }
            result = self._claim_result(tail[:100])

        claimed_role = explicit_role or (Role.SEER if prediction_match else None)
        if claimed_role is None and not target:
            return []
        self._claim_sequence += 1
        return [{
            'claim_id': self._claim_sequence,
            'speaker': speaker.name,
            'claimed_role': (
                claimed_role.value
                if claimed_role is not None
                else ''
            ),
            'target': target,
            'result': result,
            'phase': phase.value if isinstance(phase, Phase) else phase,
            'round_id': self._round_sequence,
            'text': speech[:160],
        }]

    @staticmethod
    def _extract_public_role_proof(message):
        text = str(message or '').strip()
        if re.match(r'^[^：\n]{1,40}：', text):
            return None
        if (
            '（' not in text
            and '自爆了身份' not in text
            and not text.endswith('是真正的骑士！')
        ):
            return None

        def clean_name(value):
            name = str(value or '').strip()
            for prefix in (
                '😻', '😹', '💪', '🙀', '⚔️', '🥷👑', '🤓', '⏭️',
            ):
                if name.startswith(prefix):
                    name = name[len(prefix):].lstrip()
            if name and name[0] in CIRCLED_SEAT_NUMBERS:
                name = name[1:].lstrip()
            name = re.sub(r'^\d+\s*(?:号|[.．、])\s*', '', name)
            return name.lstrip('🤖👤').strip()

        patterns = (
            (
                rf'(?P<name>.+?)（{re.escape(Role.RIDER.value)}）决斗.+?成功，是真正的骑士！',
                Role.RIDER,
            ),
            (
                rf'(?P<name>.+?)（{re.escape(Role.RIDER.value)}）决斗.+?失败，目标不是狼人，出局。',
                Role.RIDER,
            ),
            (
                rf'(?P<name>.+?)（{re.escape(Role.RIDER.value)}）是真正的骑士！',
                Role.RIDER,
            ),
            (
                rf'(?P<name>.+?)（{re.escape(Role.RIDER.value)}）决斗失败，目标不是狼人，出局。',
                Role.RIDER,
            ),
            (
                rf'(?P<name>.+?)（{re.escape(Role.HUNTER.value)}）放弃了肘击',
                Role.HUNTER,
            ),
            (
                rf'(?P<name>.+?)（{re.escape(Role.HUNTER.value)}）肘击了',
                Role.HUNTER,
            ),
            (
                rf'(?P<name>.+?) 自爆了身份，原来他是 {re.escape(Role.NERD.value)}！！！',
                Role.NERD,
            ),
            (
                rf'(?P<name>.+?)（{re.escape(Role.WHITE_WOLF.value)}）自爆并带走了',
                Role.WHITE_WOLF,
            ),
        )
        for pattern, role in patterns:
            match = re.search(pattern, text)
            if match:
                return clean_name(match.group('name')), role
        if text.endswith('是真正的骑士！') and '（' not in text:
            return clean_name(text[:-len('是真正的骑士！')]), Role.RIDER
        return None

    @staticmethod
    def _extract_public_action_fact(message):
        text = str(message or '').strip()
        if re.match(r'^[^：\n]{1,40}：', text):
            return None
        if '（' not in text:
            return None

        def clean_name(value):
            value = str(value or '').strip()
            for prefix in (
                '😻', '😹', '💪', '🙀', '⚔️', '🥷👑', '🤓', '⏭️',
            ):
                if value.startswith(prefix):
                    value = value[len(prefix):].lstrip()
            if value and value[0] in CIRCLED_SEAT_NUMBERS:
                value = value[1:].lstrip()
            value = re.sub(r'^\d+\s*(?:号|[.．、])\s*', '', value)
            return value.lstrip('🤖👤').strip()

        patterns = (
            (
                rf'(?P<actor>.+?)（{re.escape(Role.RIDER.value)}）决斗(?P<target>.+?)成功，是真正的骑士！',
                'rider_duel_success',
                '目标是狼人，目标出局，骑士存活',
            ),
            (
                rf'(?P<actor>.+?)（{re.escape(Role.RIDER.value)}）决斗(?P<target>.+?)失败，目标不是狼人，出局。',
                'rider_duel_failure',
                '目标不是狼人，骑士出局',
            ),
            (
                rf'(?P<actor>.+?)（{re.escape(Role.HUNTER.value)}）肘击了(?P<target>.+?)！',
                'hunter_shot',
                '猎人肘击目标出局',
            ),
            (
                rf'(?P<actor>.+?)（{re.escape(Role.WHITE_WOLF.value)}）自爆并带走了(?P<target>.+?)。',
                'white_wolf_explode',
                '白狼王自爆并带走目标',
            ),
        )
        for pattern, action, result in patterns:
            match = re.search(pattern, text)
            if match:
                return {
                    'action': action,
                    'actor': clean_name(match.group('actor')),
                    'target': clean_name(match.group('target')),
                    'result': result,
                }
        return None

    def public_kind(self, message):
        text = str(message or '')
        if re.match(r'^[^：\n]{1,40}：', text):
            return 'public_speech'
        if self._extract_public_role_proof(text) is not None:
            return 'public_role_proof'
        return 'public_event'

    def public_role_facts(self, manager):
        if manager is None:
            return []
        facts = []
        for item in manager.all_players:
            role = self.public_role_proofs.get(item.name)
            if role is None:
                normalized = self._normalize_display_name(item.name)
                role = next(
                    (
                        proof_role
                        for name, proof_role in self.public_role_proofs.items()
                        if self._normalize_display_name(name) == normalized
                    ),
                    None,
                )
            if role is None:
                continue
            facts.append({
                'seat': item.seat,
                'name': item.name,
                'role': role.value,
                'alive': not item.dead,
            })
        return facts

    def claim_facts(self, manager):
        return [
            self._resolve_claim_fact(claim, manager)
            for claim in self.public_claims[-20:]
        ]

    def _resolve_claim_fact(self, claim, manager):
        item = dict(claim)
        target = item.get('target')
        if isinstance(target, dict) and manager is not None:
            seat = target.get('seat')
            name = str(target.get('name') or '').strip()
            player = next(
                (
                    candidate for candidate in manager.all_players
                    if (
                        seat is not None
                        and int(getattr(candidate, 'seat', 0) or 0) == int(seat)
                    ) or (
                        name
                        and (
                            candidate.name == name
                            or self._normalize_display_name(candidate.name)
                            == self._normalize_display_name(name)
                        )
                    )
                ),
                None,
            )
            if player is not None:
                item['target'] = {
                    'seat': player.seat,
                    'name': player.name,
                }
        return item

    def team_action_facts(self, player, manager):
        if player is None or manager is None or player.kind != Kind.WEREWOLF:
            return []
        member_ids = {
            item.id for item in manager.all_players
            if item.kind == Kind.WEREWOLF and not item.dead
        }
        facts = []
        for member_id in member_ids:
            member = next(
                (
                    item for item in manager.all_players
                    if item.id == member_id
                ),
                None,
            )
            if member is None:
                continue
            for action in self.actions.get(member_id, []):
                if (
                    action.get('visibility') != 'wolf_team'
                    or action.get('round_id') != self._round_sequence
                ):
                    continue
                facts.append({
                    'actor': member.name,
                    'phase': action.get('phase', ''),
                    'command': action.get('command', ''),
                    'status': action.get('status', ''),
                    'outcome': action.get('outcome', ''),
                })
        return facts[-16:]

    def search_history(
        self,
        player_id,
        query='',
        limit=12,
        phase=None,
        before_event_id=None,
    ):
        if player_id not in self.messages:
            return []
        keyword = str(query or '').strip().lower()
        phase_value = self._normalize_phase(phase)
        before = (
            int(before_event_id)
            if before_event_id not in (None, '')
            else None
        )
        selected = []
        for item in self.messages[player_id]:
            if before is not None and int(item.get('event_id') or 0) >= before:
                continue
            if (
                phase_value
                and self._normalize_phase(item.get('phase')) != phase_value
            ):
                continue
            if keyword and keyword not in item.get('text', '').lower():
                continue
            selected.append(dict(item))
        for action in self.actions.get(player_id, []):
            action_event_id = int(action.get('event_id') or 0)
            if before is not None and action_event_id >= before:
                continue
            if (
                phase_value
                and self._normalize_phase(action.get('phase')) != phase_value
            ):
                continue
            text = f"{action.get('command', '')} {action.get('detail', '')}".strip()
            if keyword and keyword not in text.lower():
                continue
            selected.append({
                'channel': 'own_action',
                'text': json.dumps(action, ensure_ascii=False),
                'event_id': action_event_id,
            })
        return selected[-max(1, min(30, int(limit or 12))):]

    def messages_for(self, player_id, phase=None, public_safe=False):
        limits = self.PHASE_CONTEXT_CHARS.get(
            phase,
            {
                'public': self.PUBLIC_CONTEXT_CHARS,
                'private': self.PRIVATE_CONTEXT_CHARS,
            },
        )
        remaining = {
            'public': limits['public'],
            'private': limits['private'],
        }
        forced_public_ids = set()
        messages = self.messages[player_id]
        if (
            phase in (Phase.MORNING, Phase.DAY, Phase.DUSK)
            and self._round_sequence > 0
        ):
            forced_public_ids = {
                item['event_id']
                for item in messages
                if (
                    item.get('channel') == 'public'
                    and item.get('round_id') == self._round_sequence
                )
            }
            forced_chars = sum(
                len(item.get('text', ''))
                for item in messages
                if item.get('event_id') in forced_public_ids
            )
            remaining['public'] = max(
                0,
                limits['public'] - forced_chars,
            )
        recent = []
        for item in reversed(messages):
            channel = item['channel']
            if (
                public_safe
                and item.get('kind') in {
                    'wolf_chat', 'wolf_action', 'private_result',
                }
            ):
                continue
            if item.get('event_id') in forced_public_ids:
                recent.append({
                    'channel': channel,
                    'kind': item.get('kind', channel),
                    'text': item['text'],
                    'phase': item.get('phase'),
                    'round_id': item.get('round_id'),
                    'speaker': item.get('speaker'),
                })
                continue
            if remaining[channel] <= 0:
                continue
            text = item['text'][-remaining[channel]:]
            remaining[channel] -= len(text)
            recent.append({
                'channel': channel,
                'kind': item.get('kind', channel),
                'text': text,
                'phase': item.get('phase'),
                'round_id': item.get('round_id'),
                'speaker': item.get('speaker'),
            })
        guide = (
            [{'channel': 'rules', 'text': self.guides[player_id]}]
            if player_id in self.guides
            else []
        )
        return guide + list(reversed(recent))

    @staticmethod
    def _same_player_name(left, right):
        return (
            GameContext._normalize_display_name(left)
            == GameContext._normalize_display_name(right)
        )

    @staticmethod
    def _speech_body(text):
        return re.sub(
            r'^[^：\n]{1,40}：',
            '',
            str(text or ''),
            count=1,
        ).strip()

    def round_summaries(
        self,
        player,
        manager,
        limit=8,
        public_safe=False,
        exclude_round_id=None,
    ):
        if player is None:
            return []
        events = self.messages.get(player.id, [])
        actions = self.actions.get(player.id, [])
        round_ids = sorted({
            item.get('round_id')
            for item in events
            if (
                item.get('channel') == 'public'
                and int(item.get('round_id') or 0) > 0
            )
        } | {
            action.get('round_id')
            for action in actions
            if int(action.get('round_id') or 0) > 0
        })
        if exclude_round_id is not None:
            round_ids = [
                round_id for round_id in round_ids
                if round_id != exclude_round_id
            ]
        summaries = []
        for round_id in round_ids[-max(1, int(limit or 8)):]:
            round_events = [
                item for item in events
                if (
                    item.get('channel') == 'public'
                    and item.get('round_id') == round_id
                )
            ]
            own_speeches = [
                item for item in round_events
                if (
                    item.get('kind') in {'public_claim', 'public_speech'}
                    and self._same_player_name(
                        item.get('speaker'),
                        player.name,
                    )
                )
            ]
            round_claims = [
                self._resolve_claim_fact(claim, manager)
                for claim in self.public_claims
                if (
                    claim.get('round_id') == round_id
                )
            ]
            own_claims = [
                claim for claim in round_claims
                if self._same_player_name(
                        claim.get('speaker'),
                        player.name,
                )
            ]
            own_actions = [
                dict(action) for action in actions
                if action.get('round_id') == round_id
            ]
            votes = []
            skills = []
            skips = []
            for action in own_actions:
                command = str(action.get('command', '')).strip()
                target_text = f"{action.get('outcome', '')} {action.get('detail', '')}"
                target_match = re.search(r'目标=([^;；]+)', target_text)
                target = target_match.group(1).strip() if target_match else ''
                if command.startswith(('我投', '投票')):
                    votes.append({
                        'command': command,
                        'target': target,
                        'status': action.get('status'),
                    })
                elif command in {'跳过', 'SKIP'} or '弃权' in command:
                    skips.append({
                        'command': command,
                        'phase': action.get('phase'),
                    })
                elif command and command != '发言':
                    skills.append({
                        'command': command,
                        'phase': action.get('phase'),
                        'status': action.get('status'),
                        'outcome': action.get('outcome'),
                    })

            key_events = []
            for item in round_events:
                text = item.get('text', '')
                if (
                    item.get('kind') == 'public_role_proof'
                    or any(marker in text for marker in (
                        '投票结果如下',
                        '已被放逐',
                        '遇害了',
                        '警徽已',
                        '将警徽移交给',
                    ))
                ):
                    key_events.append(text[:180])
            public_claims = round_claims
            team_chat = [
                item.get('text', '')
                for item in events
                if (
                    item.get('round_id') == round_id
                    and item.get('kind') == 'wolf_chat'
                )
            ]
            wolf_ids = {
                item.id for item in manager.all_players
                if item.kind == Kind.WEREWOLF
            } if manager is not None else set()
            team_actions = []
            for member_id in wolf_ids:
                member = self._player_by_id(manager, member_id)
                if member is None:
                    continue
                for action in self.actions.get(member_id, []):
                    if (
                        action.get('round_id') != round_id
                        or action.get('visibility') != 'wolf_team'
                    ):
                        continue
                    team_actions.append({
                        'actor': member.name,
                        'phase': action.get('phase'),
                        'command': action.get('command'),
                        'status': action.get('status'),
                        'outcome': action.get('outcome'),
                    })

            summaries.append({
                'round_id': round_id,
                'self': {
                    'speech_excerpts': [
                        self._speech_body(item.get('text', ''))[:160]
                        for item in own_speeches[-2:]
                    ],
                    'claimed_roles': sorted({
                        claim.get('claimed_role')
                        for claim in own_claims
                        if claim.get('claimed_role')
                    }),
                    'reported_wolves': [
                        claim.get('target', {}).get('name')
                        for claim in own_claims
                        if (
                            claim.get('result') == 'wolf'
                            and isinstance(claim.get('target'), dict)
                        )
                    ],
                    'reported_good': [
                        claim.get('target', {}).get('name')
                        for claim in own_claims
                        if (
                            claim.get('result') == 'good'
                            and isinstance(claim.get('target'), dict)
                        )
                    ],
                    'claims': own_claims,
                    'votes': votes,
                    'skills': skills,
                    'skips': skips,
                },
                'public': {
                    'claims': public_claims,
                    'key_events': key_events[-8:],
                },
                'wolf_team': (
                    {
                        'chat': team_chat[-8:],
                        'actions': team_actions[-8:],
                    }
                    if player.kind == Kind.WEREWOLF and not public_safe
                    else None
                ),
            })
        return summaries

    def snapshot(self, player_id, manager, phase, public_safe=False):
        public_role_facts = self.public_role_facts(manager)
        public_claims = self.claim_facts(manager)
        if self._round_sequence > 0:
            public_claims = [
                claim for claim in public_claims
                if claim.get('round_id') == self._round_sequence
            ]
        role_composition = (
            [
                {'role': role, 'count': count}
                for role, count in sorted(
                    Counter(
                        item.role.value for item in manager.all_players
                    ).items()
                )
            ]
            if manager is not None
            else []
        )
        active_role_values = {
            item.role.value for item in manager.all_players
        } if manager is not None else None
        role_catalog = {
            role: definition
            for role, definition in ROLE_CATALOG.items()
            if active_role_values is None or role in active_role_values
        }
        actions = (
            [
                item for item in self.actions.get(player_id, [])
                if item.get('status') not in {'suggested', 'attempt', 'not_executed'}
                and item.get('visibility') != 'wolf_team'
            ]
            if public_safe
            else self.actions.get(player_id, [])
        )
        if self._round_sequence > 0:
            actions = [
                action for action in actions
                if action.get('round_id') == self._round_sequence
            ]
        player = self._player_by_id(manager, player_id)
        exclude_round_id = (
            self._round_sequence
            if phase in {Phase.MORNING, Phase.DAY, Phase.DUSK}
            else None
        )
        return {
            'public_role_facts': public_role_facts,
            'public_action_facts': list(self.public_action_facts[-20:]),
            'public_claims': public_claims,
            'role_composition': role_composition,
            'role_catalog': role_catalog,
            'round_summaries': self.round_summaries(
                player,
                manager,
                limit=self.PHASE_SUMMARY_LIMITS.get(phase, 4),
                public_safe=public_safe,
                exclude_round_id=exclude_round_id,
            ),
            'current_round_context_complete': (
                phase in (Phase.MORNING, Phase.DAY, Phase.DUSK)
                and self._round_sequence > 0
            ),
            'messages': self.messages_for(
                player_id,
                phase=phase,
                public_safe=public_safe,
            ),
            'actions': list(actions),
            'team_actions': self.team_action_facts(
                player,
                manager,
            ),
        }

    @staticmethod
    def _player_by_id(manager, player_id):
        if manager is None:
            return None
        return next(
            (
                player for player in manager.all_players
                if player.id == player_id
            ),
            None,
        )
