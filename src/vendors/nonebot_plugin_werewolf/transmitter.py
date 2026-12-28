import time
import asyncio
import nonebot
from nonebot import get_bot
from nonebot.log import logger
from nonebot_plugin_alconna import UniMessage
from nonebot.adapters.onebot.v11 import ActionFailed, MessageSegment


class Transmitter:
    GROUP = 627629957
    FILE_LIST_TIMEOUT = 4.0
    FILE_URL_TIMEOUT = 4.0
    CARD_SEND_TIMEOUT = 4.0
    FILE_CACHE_SECONDS = 300.0
    URL_CACHE_SECONDS = 60.0

    def __init__(self, group_id):
        self.group_id = group_id
        self.last_message_time = 0
        self.public_observer = None
        self._file_cache = {}
        self._file_cache_at = 0.0
        self._url_cache = {}

    async def send(self, msg):
        current_time = time.time()
        wait_time = max(0.0, 1.0 - (current_time - self.last_message_time))
        if wait_time > 0.0:
            await asyncio.sleep(wait_time)
        bot = get_bot()
        try:
            await bot.send_group_msg(
                group_id=self.group_id,
                message=msg,
                auto_escape=False
            )
            self.last_message_time = time.time()
            if self.public_observer:
                self.public_observer(msg)
        except ActionFailed:
            logger.debug("超时异常，请忽视！")

    async def send_forward_msg(self, msg):
        current_time = time.time()
        wait_time = max(0.0, 1.0 - (current_time - self.last_message_time))
        if wait_time > 0.0:
            await asyncio.sleep(wait_time)
        bot = get_bot()
        try:
            await bot.send_forward_msg(
                message_type='group',
                group_id=self.group_id,
                messages=msg
            )
            self.last_message_time = time.time()
            if self.public_observer:
                for node in msg:
                    self.public_observer(node.data.get('content', ''))
        except ActionFailed:
            logger.debug("超时异常，请忽视！")

    @staticmethod
    async def send_message(msg, at_sender=False):
        try:
            _ = asyncio.create_task(UniMessage.text(msg).send(at_sender=at_sender))
        except ActionFailed:
            logger.debug("超时异常，请忽视！")

    @staticmethod
    async def broadcast(player_list, msg):
        for player in player_list:
            await player.send(msg)

    async def ban(self, player_id: int, duration: int):
        if int(player_id) <= 0:
            return
        bot = get_bot()
        try:
            await asyncio.wait_for(
                bot.set_group_ban(
                    group_id=self.group_id,
                    user_id=player_id,
                    duration=duration
                ),
                timeout=4.0,
            )
        except Exception as exc:
            # 机器人没有权限禁言管理员/群主时不能让游戏流程卡住。
            logger.debug(f"禁言调用未完成，继续游戏：{type(exc).__name__}")

    async def set_name(self, user_id, name):
        if int(user_id) <= 0:
            return
        await nonebot.get_bot().set_group_card(
            group_id=self.group_id,
            user_id=user_id,
            card=name
        )

    async def transform_in(self):
        try:
            await self.set_name(nonebot.get_bot().self_id, '🙀雪豹杀🙀')
            # await nonebot.get_bot().set_qq_avatar(file=r'C:\BOT\mybot\data\nonebot_plugins_werewolf\background.png')
        except Exception as e:
            print(e)

    async def transform_out(self):
        try:
            await self.set_name(nonebot.get_bot().self_id, '牢雪豹')
            # await nonebot.get_bot().set_qq_avatar(file=r'C:\BOT\mybot\data\nonebot_plugins_werewolf\leopard.jpg')
        except Exception as e:
            print(e)

    async def send_card(self, title, music, picture):
        audio_url, img_url = await asyncio.gather(
            self._get_file_url(music),
            self._get_file_url(picture),
        )
        await asyncio.wait_for(
            self.send(
                MessageSegment(
                    "music",
                    {
                        "type": "custom",
                        "url": 'www.baidu.com',
                        'audio': audio_url['url'],
                        "title": title,
                        "image": img_url['url'],
                    }
                )
            ),
            timeout=self.CARD_SEND_TIMEOUT,
        )

    async def play_music(self, title, filename):
        try:
            started = time.perf_counter()
            file_lookup = await self._get_file_lookup()
            if filename not in file_lookup or 'background.webp' not in file_lookup:
                file_lookup = await self._get_file_lookup(force=True)
            music = file_lookup[filename]
            picture = file_lookup['background.webp']
            listed_at = time.perf_counter()
            music_result, picture_result = await asyncio.gather(
                self._get_file_url(music),
                self._get_file_url(picture),
            )
            urls_at = time.perf_counter()
            await asyncio.wait_for(
                self.send(
                    MessageSegment(
                        "music",
                        {
                            "type": "custom",
                            "url": 'www.baidu.com',
                            'audio': music_result['url'],
                            "title": title,
                            "image": picture_result['url'],
                        },
                    )
                ),
                timeout=self.CARD_SEND_TIMEOUT,
            )
            logger.info(
                '狼人杀音乐卡片耗时：文件 %.3fs，URL %.3fs，发送 %.3fs',
                listed_at - started,
                urls_at - listed_at,
                time.perf_counter() - urls_at,
            )
        except Exception as exc:
            logger.warning(f'狼人杀媒体不可用，继续文字游戏：{type(exc).__name__}')

    async def _get_file_lookup(self, *, force=False):
        now = time.monotonic()
        if (not force and self._file_cache
                and now - self._file_cache_at < self.FILE_CACHE_SECONDS):
            return self._file_cache
        file_data = await asyncio.wait_for(
            nonebot.get_bot().get_group_root_files(group_id=Transmitter.GROUP),
            timeout=self.FILE_LIST_TIMEOUT,
        )
        self._file_cache = {
            item["file_name"]: item["file_id"]
            for item in file_data.get("files", [])
        }
        self._file_cache_at = now
        return self._file_cache

    async def _get_file_url(self, file_id):
        now = time.monotonic()
        cached = self._url_cache.get(str(file_id))
        if cached and now - cached[0] < self.URL_CACHE_SECONDS:
            return cached[1]
        result = await asyncio.wait_for(
            nonebot.get_bot().get_group_file_url(
                group_id=Transmitter.GROUP,
                file_id=file_id,
                busid=0,
            ),
            timeout=self.FILE_URL_TIMEOUT,
        )
        self._url_cache[str(file_id)] = (now, result)
        return result

    @staticmethod
    async def get_file_by_name(name: str) -> str:
        file_data = await nonebot.get_bot().get_group_root_files(
            group_id=Transmitter.GROUP
        )
        files = file_data["files"]
        for file_info in files:
            if file_info["file_name"] == name:
                return file_info["file_id"]
        raise FileNotFoundError(f"文件 '{name}' 不存在于群文件中")
