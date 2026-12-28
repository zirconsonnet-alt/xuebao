"""AI 助手对话与菜单运行时。"""

import random
from pathlib import Path
from typing import Any, Dict, List

import nonebot
from nonebot.adapters.onebot.v11 import ActionFailed, Message, MessageSegment
from nonebot_plugin_alconna import UniMessage

from src.support.core import ServerType, TTSType, make_dict, process_text
from src.support.group import wait_for

from .common import (
    BASE_MENU_ITEMS,
    CHARACTER_SWITCHING_ENABLED,
    LOCKED_CHARACTER_NAME,
    MenuItem,
    RANDOM_ACTIONS,
    _strip_model_thought,
    config,
)
from .config_runtime import AIAssistantConfigRuntimeMixin
from .message_history import sanitize_tool_history, trim_tool_history


def _describe_audio_file(path: str) -> str:
    audio_path = Path(path)
    try:
        exists = audio_path.exists()
        size = audio_path.stat().st_size if exists else 0
        return f"path={audio_path}, exists={exists}, size={size}"
    except Exception as exc:
        return f"path={audio_path}, stat_error={exc!r}"


class AIAssistantDialogRuntimeMixin:
    def _can_record_group_output(self) -> bool:
        return getattr(self, "server_type", None) == ServerType.GROUP.value

    def _record_group_text_output(
        self,
        message: str,
        *,
        message_result: Any = None,
        remember_only: bool = False,
    ):
        if not self._can_record_group_output():
            return

        from .message_bridge import record_group_output

        record_group_output(
            int(self.server_id),
            message,
            message_result=message_result,
            remember_only=remember_only,
            self_id=getattr(self, "bot_self_id", None),
        )

    def _record_group_audio_output(
        self,
        *,
        transcript: str = "",
        message_result: Any = None,
        remember_only: bool = False,
    ):
        if not self._can_record_group_output():
            return

        from .message_bridge import record_group_media_output

        record_group_media_output(
            int(self.server_id),
            text=transcript,
            markers=["[语音]"],
            message_result=message_result,
            remember_only=remember_only,
            self_id=getattr(self, "bot_self_id", None),
        )

    def _bind_runtime_bot(self, bot: Any = None):
        if bot is not None:
            self._runtime_bot = bot
            bot_self_id = str(getattr(bot, "self_id", "") or "")
            if not getattr(self, "bot_self_id", "") or not bot_self_id or self.bot_self_id == bot_self_id:
                self._runtime_bot_self_id = bot_self_id

    def _get_runtime_bot(self, bot: Any = None):
        if bot is not None:
            self._runtime_bot = bot
            return bot

        try:
            bots = nonebot.get_bots()
        except Exception:
            bots = {}
        assigned = str(getattr(self, "bot_self_id", "") or getattr(self, "_runtime_bot_self_id", "") or "")
        if assigned and assigned in bots:
            self._runtime_bot = bots[assigned]
            self._runtime_bot_self_id = assigned
            return self._runtime_bot

        runtime_bot = getattr(self, "_runtime_bot", None)
        if runtime_bot is not None:
            if not assigned or str(getattr(runtime_bot, "self_id", "") or "") == assigned:
                return runtime_bot
        if not bots:
            return None

        runtime_bot = next(iter(bots.values()))
        self._runtime_bot = runtime_bot
        self._runtime_bot_self_id = str(getattr(runtime_bot, "self_id", "") or "")
        return runtime_bot

    async def send_text(
        self,
        message: str,
        at_sender: bool = False,
        *,
        at_user_id: int | None = None,
        record_history: bool = True,
    ):
        try:
            receipt: Any = None
            should_at_user = (
                at_user_id is not None
                and getattr(self, "server_type", None) == ServerType.GROUP.value
            )
            runtime_bot = self._get_runtime_bot()
            if should_at_user and runtime_bot is not None:
                from src.support.group import build_group_message

                rendered_message = build_group_message(message, at_user_id=at_user_id)
                receipt = await runtime_bot.send_group_msg(
                    group_id=int(self.server_id),
                    message=rendered_message,
                )
            else:
                receipt = await UniMessage.text(message).send(at_sender=at_sender)
            self._record_group_text_output(
                message,
                message_result=receipt,
                remember_only=(not record_history),
            )
            return receipt
        except Exception:
            return None

    async def quote_target_available(self, message_id, *, allow_bot=False):
        runtime_bot = self._get_runtime_bot()
        if runtime_bot is None:
            return False
        try:
            original = await runtime_bot.get_msg(message_id=int(message_id))
            if not original or int(original.get('message_id') or 0) != int(message_id):
                return False
            if original.get('group_id') and int(original['group_id']) != int(self.server_id):
                return False
            sender_id = int((original.get('sender') or {}).get('user_id') or 0)
            return bool(sender_id and (allow_bot or sender_id != int(runtime_bot.self_id)))
        except Exception:
            return False

    async def send_quoted_text(self, text, message_id, *, allow_bot=False):
        """自主回复只走 QQ 原生引用，引用或发送失败就放弃。"""
        runtime_bot = self._get_runtime_bot()
        if runtime_bot is None or not await self.quote_target_available(message_id, allow_bot=allow_bot):
            return None
        try:
            receipt = await runtime_bot.send_group_msg(group_id=int(self.server_id), message=Message(MessageSegment.reply(int(message_id))) + MessageSegment.text(str(text)))
            self._record_group_text_output(text, message_result=receipt, remember_only=True)
            return receipt
        except Exception as exc:
            print(f'[自主回复] 引用无效或发送失败，放弃本次回复: {exc}')
            return None

    async def send_audio(self, path: str, transcript: str = "", *, record_history: bool = True):
        audio_file_debug = _describe_audio_file(path)
        print(f"[AI TTS] 准备发送语音: {audio_file_debug}")
        try:
            receipt = await UniMessage.audio(path=path).send()
            print(f"[AI TTS] 语音发送成功: receipt={receipt!r}")
            self._record_group_audio_output(
                transcript=transcript,
                message_result=receipt,
                remember_only=(not record_history),
            )
            return receipt
        except ActionFailed as exc:
            print(f"[AI TTS] 语音发送失败 ActionFailed: {audio_file_debug}, error={exc!r}")
        except Exception as exc:
            print(f"[AI TTS] 语音发送异常: {audio_file_debug}, error={exc!r}")

    async def send_voice_tencent(
        self,
        character_id: str,
        message: str,
        transcript: str = "",
        *,
        record_history: bool = True,
    ):
        if self.server_type != ServerType.GROUP.value:
            return None  # QQ 的腾讯角色语音接口仅支持群聊，不把私聊 QQ 号当群号。
        runtime_bot = self._get_runtime_bot()
        if runtime_bot is None:
            return None
        receipt = await runtime_bot.call_api('send_group_ai_record', group_id=str(self.server_id),
                                             character=character_id, text=message)
        self._record_group_audio_output(transcript=transcript or message, message_result=receipt,
                                        remember_only=(not record_history))
        return receipt

    async def send(
        self,
        message: str,
        service_config: Dict[str, Any] = None,
        *,
        at_user_id: int | None = None,
        record_history: bool = True,
    ):
        service_config = service_config or {}
        voice_enable = service_config.get("voice_enable", self.voice_enable)
        music_enable = service_config.get("music_enable", self.music_enable)

        message = _strip_model_thought(message)
        if not message or not message.strip():
            return
        display_text = process_text(message, for_speech=False)

        if voice_enable and self.character:
            speech_text = process_text(message, for_speech=True)
            if not speech_text or len(speech_text.strip()) < 2:
                print(f"[TTS] 语音文本过短，改为发送文本: '{speech_text}'")
                return await self.send_text(
                    display_text if display_text else message,
                    at_user_id=at_user_id,
                    record_history=record_history,
                )

            if self.character.tts_type == TTSType.TENCENT:
                try:
                    receipt = await self.send_voice_tencent(
                        self.character.voice_id,
                        speech_text,
                        transcript=display_text or message,
                        record_history=record_history,
                    )
                except Exception:
                    receipt = None
                if receipt is not None:
                    return receipt
                return await self.send_text(display_text, at_user_id=at_user_id, record_history=record_history)
            elif self.speech_generator:
                audio_path = await self.speech_generator.gen_speech(
                    speech_text,
                    self.character.voice_id,
                    music_enable,
                )
                if audio_path:
                    receipt = await self.send_audio(
                        audio_path,
                        transcript=display_text or message,
                        record_history=record_history,
                    )
                    if receipt is not None:
                        return receipt
                    return await self.send_text(display_text, at_user_id=at_user_id, record_history=record_history)
                else:
                    return await self.send_text(display_text, at_user_id=at_user_id, record_history=record_history)
            else:
                return await self.send_text(display_text, at_user_id=at_user_id, record_history=record_history)
        else:
            return await self.send_text(display_text, at_user_id=at_user_id, record_history=record_history)

    async def switch_character(self, target_name: str) -> bool:
        if not CHARACTER_SWITCHING_ENABLED or target_name != LOCKED_CHARACTER_NAME:
            return False
        return await self._with_conversation_lock(self._switch_character_now, target_name)

    async def _with_conversation_lock(self, action, *args):
        from .model_requests import current_model_run
        state = getattr(self, '_conversation_state', None)
        run = current_model_run()
        if state is not None and not (getattr(run, 'active', False) and run.state is state):
            async with state.lock:
                return await action(*args)
        return await action(*args)

    async def _switch_character_now(self, target_name: str) -> bool:
        if target_name not in self.character_dict:
            return False

        previous_name = self.character.name if self.character else None
        new_character = self.character_dict[target_name]
        self.set_character(new_character, previous_name)
        self._config["current_character"] = target_name
        self._save_config()
        await self.send(self.character.on_switch_msg)
        return True

    def set_character(self, character, previous_name: str = None):
        self.character = character
        self._update_speech_generator()

        transition_note = ""
        if previous_name and previous_name != character.name:
            transition_note = f"（注意：在之前的对话中你被称为{previous_name}，现在你的身份是{character.name}）"

        tools_note = f"""你是群聊机器人“雪豹”，你必须严格遵守“工具优先与可审计交付”协议。
            【总原则：工具是能力边界】
            - 只要某个任务在工具清单中有对应工具，你必须优先调用工具完成。
            - 禁止用纯文本“假装已经做了工具能做的事”。
            - 任何时候都不能编造工具输出、不能编造已发送的图片/文件、不能编造查询到的结果。

            【强制工具调用（Hard MUST Call）】
            1) 用户请求画图/出图/生成图片时，必须调用生成工具。
            2) 只有当当前用户明确要求看图/识图，或者当前消息、被回复消息里的图片引用会直接影响回答时，才调用图片描述工具。
               不要因为群聊历史里出现过图片、表情包或聊天背景中带了图片引用，就主动调用图片描述工具。
            3) 用户目标明确属于工具能力范围时，必须调用对应工具。

            【工具目录按需加载】
            - 业务工具按类别分层存放：先根据用户意图判断属于哪一类，调用 open_tool_category 打开对应类别，
              或调用 search_tools 用自然语言搜索；下一轮请求会带上该类别的完整工具定义，再直接调用业务工具。
            - 不要因为当前请求里暂时看不到某项业务工具就回答“没有这个能力”，先打开可能相关的类别或搜索。
            - open_tool_category 和 search_tools 只负责查找/加载工具，不直接回复用户。

            【游戏常用术语】
            “牢大”指猎人；“傻豹”指白痴；“猎豹人”指狼人；“训豹师”指预言家；
            “乌云盖雪”指女巫；“黑豹”指骑士。它们只是项目内称呼，不表示当前对局状态；
            回答平衡性或规则问题时按对应角色理解，需要具体对局信息时再查询实际规则或记录。

            现在开始工作。
        """
        base_config = character.generate_configuration(transition_note)
        full_config = base_config + tools_note

        new_msg = make_dict("system", full_config)
        if len(self.msg_list) == 0:
            self.msg_list.append(new_msg)
        else:
            self.msg_list[0] = new_msg

    async def set_nickname(self):
        from nonebot.matcher import current_bot
        from src.services.local_interactions import change_private_setting
        await self.send_text("想用什么小名召唤我？")
        event = await self._private_menu_input()
        if event:
            name = event.get_message().extract_plain_text().strip()
            if name not in {"退出", "取消", "算了"}:
                await change_private_setting(current_bot.get(), event, self, ("nickname", name))

    async def clear_conversation(self):
        return await self._with_conversation_lock(self._clear_conversation_now)

    async def _clear_conversation_now(self):
        self.msg_list = [self.msg_list[0]] if self.msg_list else []
        state = getattr(self, '_conversation_state', None)
        if state is not None:
            state.recent.clear()
            state.tasks.clear()
            state.window = None
            state.save('recent', [])
            state.save('tasks', [])
        clear_private = getattr(self, "clear_private_history", None)
        if callable(clear_private):
            clear_private()
        await self.send("呜呜，头好痛...")

    async def switch_character_menu(self):
        if not CHARACTER_SWITCHING_ENABLED:
            return
        await self.send_text(f"可用的人格如下：\n{'，'.join(self.get_character_names())}。")
        target_name = await wait_for(10)
        if target_name:
            for name in self.get_character_names():
                if target_name.startswith(name):
                    await self.switch_character(name)
                    break

    def add_message(self, record: Dict):
        self.add_messages([record])

    def add_messages(self, records: List[Dict]):
        for record in records:
            record_text = record.get("content") or ""
            if len(record_text) > config.max_single_msg_length:
                record["content"] = record_text[-config.max_single_msg_length:]
        self.msg_list.extend(records)
        self.truncate_msg_list()

    def clean_invalid_tool_calls(self):
        self.msg_list = sanitize_tool_history(self.msg_list)

    def truncate_msg_list(self):
        self.msg_list = trim_tool_history(
            self.msg_list, max_count=config.max_msg_count, max_length=config.max_total_length,
        )

    def _get_menu_items(self) -> List[MenuItem]:
        return BASE_MENU_ITEMS

    def _build_menu_text(self) -> str:
        lines = [
            "------*AI助手菜单*------",
            f"{self.character.name if self.character else 'AI'}为您服务！",
        ]
        for item in self._get_menu_items():
            if item.getter:
                value = item.getter(self)
                status = ("开" if value else "关") if item.is_toggle else (value if value else "无")
                lines.append(f"*{item.key}.{item.label}：{status}；")
            else:
                lines.append(f"*{item.key}.{item.label}。")
        lines.append("可回复序号或直接说要改什么。")
        lines.append(random.choice(RANDOM_ACTIONS))
        return "\n".join(lines)

    async def _private_menu_input(self, titles=()):
        from nonebot.adapters.onebot.v11 import PrivateMessageEvent
        from nonebot.matcher import current_event
        from nonebot_plugin_waiter import waiter
        from src.services.menu_navigation import menu_choice
        origin = current_event.get()

        @waiter(waits=["message"], block=True)
        async def receive(event: PrivateMessageEvent):
            if (event.self_id, event.user_id) != (origin.self_id, origin.user_id):
                return
            message = event.get_message()
            text = message.extract_plain_text().strip()
            if not text or text.startswith("/") or any(seg.type != "text" for seg in message):
                return
            if not titles:
                return event
            choice = menu_choice(text.removeprefix("修改"), titles)
            if choice in {item.key for item in self._get_menu_items()} or choice == "退出":
                return event, choice

        return await receive.wait(timeout=10, default=None)

    async def text_menu(self):
        from nonebot.matcher import current_bot
        from src.services.local_interactions import change_private_setting
        await self.send_text(self._build_menu_text())
        items = self._get_menu_items()
        response = await self._private_menu_input([item.label for item in items])
        if not response:
            return
        event, choice = response
        for item in items:
            if choice == item.key and item.action:
                if item.action == "clear_conversation":
                    await change_private_setting(current_bot.get(), event, self, ("clear", None))
                else:
                    await getattr(self, item.action)()
                return


class AIAssistantBaseRuntimeMixin(
    AIAssistantConfigRuntimeMixin,
    AIAssistantDialogRuntimeMixin,
):
    pass


