import asyncio
import importlib
import os.path
import shutil
import time
import uuid
from pathlib import Path
from functools import wraps
from html import unescape
from typing import cast, Iterable, Union
from urllib.parse import parse_qs, unquote, urljoin

from nonebot import get_driver, on_command
from nonebot.adapters.onebot.v11 import Message, Event, Bot, MessageSegment, GROUP_ADMIN, GROUP_OWNER
from nonebot.adapters.onebot.v11.event import GroupMessageEvent, PrivateMessageEvent
from nonebot.exception import FinishedException
from nonebot.matcher import current_bot, current_event
from nonebot.permission import SUPERUSER
from nonebot.rule import to_me

from .config import Config
# noinspection PyUnresolvedReferences
from .constants import COMMON_HEADER, URL_TYPE_CODE_DICT, DOUYIN_VIDEO, GENERAL_REQ_LINK, XHS_REQ_LINK, DY_TOUTIAO_INFO, \
    BILIBILI_HEADER, NETEASE_API_CN, NETEASE_TEMP_API, VIDEO_MAX_MB, \
    WEIBO_SINGLE_INFO, KUGOU_TEMP_API
from .core.acfun import parse_url, download_m3u8_videos, parse_m3u8, merge_ac_file_to_mp4
from .core.bili23 import (
    convert_file_to_mp4,
    download_b_file,
    merge_file_to_mp4,
)
from .core.common import *
from .core.tiktok import generate_x_bogus_url, dou_transfer_other
from .core.weibo import mid2id
from .core.ytdlp import get_video_title, download_ytb_video


def _load_bilibili_api_runtime():
    try:
        bilibili_api_module = importlib.import_module("bilibili_api")
        favorite_list_module = importlib.import_module("bilibili_api.favorite_list")
        opus_module = importlib.import_module("bilibili_api.opus")
        video_module = importlib.import_module("bilibili_api.video")
    except ModuleNotFoundError as exc:
        if exc.name not in {
            "bilibili_api",
            "bilibili_api.favorite_list",
            "bilibili_api.opus",
            "bilibili_api.video",
        }:
            raise
        raise ModuleNotFoundError(
            "nonebot_plugin_resolver 缺少硬依赖 `bilibili-api-python`，"
            "请先执行 `poetry install` 或安装该发布包后再启动 resolver 服务"
        ) from exc

    return (
        bilibili_api_module.video,
        bilibili_api_module.Credential,
        bilibili_api_module.live,
        bilibili_api_module.article,
        favorite_list_module.get_video_favorite_list_content,
        opus_module.Opus,
        video_module.VideoDownloadURLDataDetecter,
    )


video, Credential, live, article, get_video_favorite_list_content, Opus, VideoDownloadURLDataDetecter = (
    _load_bilibili_api_runtime()
)

# 配置加载
global_config = Config.parse_obj(get_driver().config.dict())
# 全局名称
GLOBAL_NICKNAME: str = str(getattr(global_config, "r_global_nickname", ""))
# 🪜地址
resolver_proxy: str = getattr(global_config, "resolver_proxy", "http://127.0.0.1:7890")
# 是否是海外服务器
IS_OVERSEA: bool = bool(getattr(global_config, "is_oversea", False))
# 哔哩哔哩限制的最大视频时长（默认8分钟），单位：秒
VIDEO_DURATION_MAXIMUM: int = int(getattr(global_config, "video_duration_maximum", 480))
RESOLVER_SHARED_VIDEO_DIR = Path(
    os.getenv(
        "RESOLVER_SHARED_VIDEO_DIR",
        str(Path.cwd() / "data" / "resolver" / "shared"),
    )
).resolve()
# 全局解析内容控制
GLOBAL_RESOLVE_CONTROLLER: list = split_and_strip(str(getattr(global_config, "global_resolve_controller", "[]")), ",")
# 哔哩哔哩的 SESSDATA
BILI_SESSDATA: str = str(getattr(global_config, "bili_sessdata", ""))
# 构建哔哩哔哩的Credential
credential = Credential(sessdata=BILI_SESSDATA)


def _normalize_shared_text(raw_text: str) -> str:
    text = unescape(unquote(str(raw_text or "")))
    return (
        text.replace("\\\\/", "/")
        .replace("\\/", "/")
        .replace('\\"', '"')
        .replace("\\u002F", "/")
        .replace("\\u002f", "/")
        .replace("\\u003A", ":")
        .replace("\\u003a", ":")
        .replace("\\u0026", "&")
    )


def normalize_bilibili_target(raw_text: str) -> str:
    text = _normalize_shared_text(raw_text)
    short_match = re.search(
        r"https?://(?:b23\.tv|bili2233\.cn)/"
        r"[A-Za-z\d._?%&+\-=\/#]+",
        text,
        re.IGNORECASE,
    )
    if short_match:
        short_url = short_match.group(0).rstrip("),，。；;]}")
        current_url = short_url
        for _attempt in range(3):
            try:
                response = httpx.get(
                    current_url,
                    headers=BILIBILI_HEADER,
                    follow_redirects=False,
                    timeout=15,
                )
            except Exception:
                break
            location = unescape(str(response.headers.get("location") or "")).strip()
            if location:
                candidate = urljoin(current_url, location)
                video_match = re.search(
                    r"https?://(?:m\.|www\.)?bilibili\.com/video/[^?\s\"']+",
                    candidate,
                    re.IGNORECASE,
                )
                if video_match:
                    return video_match.group(0)
                if "b23.tv" in candidate or "bili2233.cn" in candidate:
                    current_url = candidate
                    continue
                return candidate
            response_text = _normalize_shared_text(response.text[:20000])
            embedded_match = re.search(
                r"https?://(?:m\.|www\.)?bilibili\.com/video/"
                r"[A-Za-z\d]+(?:[?][^\s\"'<>]*)?",
                response_text,
                re.IGNORECASE,
            )
            if embedded_match:
                return unescape(embedded_match.group(0))
            break
        return current_url
    url_match = re.search(
        r"https?://(?:m\.|www\.|space\.|live\.)?bilibili\.com/"
        r"[A-Za-z\d._?%&+\-=\/#]*",
        text,
        re.IGNORECASE,
    )
    if url_match:
        return url_match.group(0).rstrip("),，。；;]}")
    bv_match = re.search(r"BV[0-9A-Za-z]{10}", text)
    if bv_match:
        return f"https://www.bilibili.com/video/{bv_match.group(0)}"
    return ""


def _bilibili_stream_urls(item: dict) -> list[str]:
    urls: list[str] = []

    def append(value) -> None:
        if isinstance(value, str):
            normalized = value.strip()
            if normalized and normalized not in urls:
                urls.append(normalized)
        elif isinstance(value, (list, tuple)):
            for nested in value:
                append(nested)

    for key in ("base_url", "baseUrl", "url", "backup_url", "backupUrl"):
        append(item.get(key))
    return urls


def select_bilibili_media_stream_candidates(
    download_url_data: dict,
) -> tuple[list[str], list[str], list[str]]:
    payload = download_url_data if isinstance(download_url_data, dict) else {}
    dash = payload.get("dash") if isinstance(payload.get("dash"), dict) else {}

    videos = [
        item
        for item in dash.get("video", [])
        if isinstance(item, dict) and _bilibili_stream_urls(item)
    ]
    audios = [
        item
        for item in dash.get("audio", [])
        if isinstance(item, dict) and _bilibili_stream_urls(item)
    ]
    if videos:
        videos.sort(
            key=lambda item: (
                str(item.get("codecs") or "").lower().startswith("avc1"),
                int(item.get("codecid") or 0) == 7,
                int(item.get("id") or 0),
                int(item.get("bandwidth") or 0),
            ),
            reverse=True,
        )
    if audios:
        audios.sort(
            key=lambda item: (
                int(item.get("id") or 0),
                int(item.get("bandwidth") or 0),
            ),
            reverse=True,
        )

    video_urls: list[str] = []
    for item in videos:
        for url in _bilibili_stream_urls(item):
            if url not in video_urls:
                video_urls.append(url)
    audio_urls: list[str] = []
    for item in audios:
        for url in _bilibili_stream_urls(item):
            if url not in audio_urls:
                audio_urls.append(url)

    durls = payload.get("durl") if isinstance(payload.get("durl"), list) else []
    direct_urls: list[str] = []
    for item in durls:
        if isinstance(item, dict):
            for url in _bilibili_stream_urls(item):
                if url not in direct_urls:
                    direct_urls.append(url)
    return video_urls, audio_urls, direct_urls


def select_bilibili_media_streams(
    download_url_data: dict,
) -> tuple[str, str, str]:
    video_urls, audio_urls, direct_urls = (
        select_bilibili_media_stream_candidates(download_url_data)
    )
    return (
        video_urls[0] if video_urls else "",
        audio_urls[0] if audio_urls else "",
        direct_urls[0] if direct_urls else "",
    )


class _ResolverRuntimeResponder:
    @classmethod
    async def send(cls, message, **kwargs):
        bot = current_bot.get()
        event = current_event.get()
        return await bot.send(event=event, message=message, **kwargs)

    @classmethod
    async def finish(cls, message=None, **kwargs):
        if message is not None:
            await cls.send(message, **kwargs)
        raise FinishedException


bili23 = _ResolverRuntimeResponder
douyin = _ResolverRuntimeResponder
tik = _ResolverRuntimeResponder
acfun = _ResolverRuntimeResponder
twit = _ResolverRuntimeResponder
xhs = _ResolverRuntimeResponder
y2b = _ResolverRuntimeResponder
ncm = _ResolverRuntimeResponder
weibo = _ResolverRuntimeResponder
kg = _ResolverRuntimeResponder

enable_resolve = on_command('开启解析', rule=to_me(), permission=GROUP_ADMIN | GROUP_OWNER | SUPERUSER)
disable_resolve = on_command('关闭解析', rule=to_me(), permission=GROUP_ADMIN | GROUP_OWNER | SUPERUSER)
check_resolve = on_command('查看关闭解析', permission=SUPERUSER)

# 内存中关闭解析的名单，第一次先进行初始化
resolve_shutdown_list_in_memory: list = load_or_initialize_list()


def _normalize_shutdown_targets(raw_targets) -> list[int]:
    normalized: list[int] = []
    seen: set[int] = set()
    for item in raw_targets or []:
        if isinstance(item, int):
            target_id = item
        elif isinstance(item, str) and item.isdigit():
            target_id = int(item)
        else:
            continue
        if target_id in seen:
            continue
        seen.add(target_id)
        normalized.append(target_id)
    return normalized


def get_shutdown_list_snapshot() -> list[int]:
    return list(_normalize_shutdown_targets(resolve_shutdown_list_in_memory))


def replace_shutdown_list(group_ids, *, persist: bool = True) -> list[int]:
    normalized = _normalize_shutdown_targets(group_ids)
    resolve_shutdown_list_in_memory.clear()
    resolve_shutdown_list_in_memory.extend(normalized)
    if persist:
        save_sub_user(normalized)
    return list(normalized)


def enable_target(target_id: int, *, persist: bool = True) -> bool:
    updated = [item for item in get_shutdown_list_snapshot() if item != int(target_id)]
    changed = len(updated) != len(resolve_shutdown_list_in_memory)
    replace_shutdown_list(updated, persist=persist)
    return changed


def disable_target(target_id: int, *, persist: bool = True) -> bool:
    normalized = get_shutdown_list_snapshot()
    target = int(target_id)
    if target in normalized:
        replace_shutdown_list(normalized, persist=persist)
        return False
    normalized.append(target)
    replace_shutdown_list(normalized, persist=persist)
    return True


def resolve_handler(func):
    """
    解析控制装饰器
    :param func:
    :return:
    """

    @wraps(func)
    async def wrapper(*args, **kwargs):
        # 假设 `event` 是通过被装饰函数的参数传入的
        event = kwargs.get('event') or args[1]  # 根据位置参数或者关键字参数获取 event
        send_id = get_id_both(event)

        if send_id not in resolve_shutdown_list_in_memory:
            return await func(*args, **kwargs)
        else:
            logger.info(f"发送者/群 {send_id} 已关闭解析，不再执行")
            return None

    return wrapper


@enable_resolve.handle()
async def enable(bot: Bot, event: Event):
    """
    开启解析
    :param bot:
    :param event:
    :return:
    """
    send_id = get_id_both(event)
    if enable_target(send_id):
        logger.info(resolve_shutdown_list_in_memory)
        await enable_resolve.finish('解析已开启')
    else:
        await enable_resolve.finish('解析已开启，无需重复开启')


@disable_resolve.handle()
async def disable(bot: Bot, event: Event):
    """
    关闭解析
    :param bot:
    :param event:
    :return:
    """
    send_id = get_id_both(event)
    if disable_target(send_id):
        logger.info(resolve_shutdown_list_in_memory)
        await disable_resolve.finish('解析已关闭')
    else:
        await disable_resolve.finish('解析已关闭，无需重复关闭')


@check_resolve.handle()
async def check_disable(bot: Bot, event: Event):
    """
    查看关闭解析
    :param bot:
    :param event:
    :return:
    """
    memory_disable_list = [str(item) + "--" + (await bot.get_group_info(group_id=item))['group_name'] for item in
                           resolve_shutdown_list_in_memory]
    memory_disable_list = "1. 在【内存】中的名单有：\n" + '\n'.join(memory_disable_list)
    persistence_disable_list = [str(item) + "--" + (await bot.get_group_info(group_id=item))['group_name'] for item in
                                list(load_sub_user())]
    persistence_disable_list = "2. 在【持久层】中的名单有：\n" + '\n'.join(persistence_disable_list)

    await check_resolve.send(Message("已经发送到私信了~"))
    await bot.send_private_msg(user_id=event.user_id, message=Message(
        "[nonebot-plugin-resolver 关闭名单如下：]" + "\n\n" + memory_disable_list + '\n\n' + persistence_disable_list + "\n\n" + "🌟 温馨提示：如果想关闭解析需要艾特我然后输入: 关闭解析"))


def resolve_controller(func):
    """
        将装饰器应用于函数，通过装饰器自动判断是否允许执行函数
    :param func:
    :return:
    """

    logger.debug(
        f"[nonebot-plugin-resolver][解析全局控制] 加载 {func.__name__} {'禁止' if func.__name__ in GLOBAL_RESOLVE_CONTROLLER else '允许'}")

    @wraps(func)
    async def wrapper(*args, **kwargs):
        # 判断函数名是否在允许列表中
        if func.__name__ not in GLOBAL_RESOLVE_CONTROLLER:
            logger.info(f"[nonebot-plugin-resolver][解析全局控制] {func.__name__}...")
            return await func(*args, **kwargs)
        else:
            logger.warning(f"[nonebot-plugin-resolver][解析全局控制] {func.__name__} 被禁止执行")
            return None

    return wrapper


@resolve_handler
@resolve_controller
async def bilibili(bot: Bot, event: Event) -> None:
    """
        哔哩哔哩解析
    :param bot:
    :param event:
    :return:
    """
    # 消息
    url = normalize_bilibili_target(str(event.message))
    if not url:
        await bili23.send("没有从分享内容中识别到可解析的 B 站视频链接。")
        return
    # ===============发现解析的是动态，转移一下===============
    if ('t.bilibili.com' in url or '/opus' in url) and BILI_SESSDATA != '':
        # 去除多余的参数
        if '?' in url:
            url = url[:url.index('?')]
        dynamic_id = int(re.search(r'[^/]+(?!.*/)', url)[0])
        dynamic_info = await Opus(dynamic_id, credential).get_info()
        # 这里比较复杂，暂时不用管，使用下面这个算法即可实现哔哩哔哩动态转发
        if dynamic_info is not None:
            title = dynamic_info['item']['basic']['title']
            paragraphs = []
            for module in dynamic_info['item']['modules']:
                if 'module_content' in module:
                    paragraphs = module['module_content']['paragraphs']
                    break
            desc = paragraphs[0]['text']['nodes'][0]['word']['words']
            pics = paragraphs[1]['pic']['pics']
            await bili23.send(Message(f"{GLOBAL_NICKNAME}识别：B站动态，{title}\n{desc}"))
            send_pics = []
            for pic in pics:
                img = pic['url']
                send_pics.append(make_node_segment(bot.self_id, MessageSegment.image(img)))
            # 发送异步后的数据
            await send_forward_both(bot, event, send_pics)
        return
    # 直播间识别
    if 'live' in url:
        # https://live.bilibili.com/30528999?hotRank=0
        room_id = re.search(r'\/(\d+)$', url).group(1)
        room = live.LiveRoom(room_display_id=int(room_id))
        room_info = (await room.get_room_info())['room_info']
        title, cover, keyframe = room_info['title'], room_info['cover'], room_info['keyframe']
        await bili23.send(Message([MessageSegment.image(cover), MessageSegment.image(keyframe),
                                   MessageSegment.text(f"{GLOBAL_NICKNAME}识别：哔哩哔哩直播，{title}")]))
        return
    # 专栏识别
    if 'read' in url:
        read_id = re.search(r'read\/cv(\d+)', url).group(1)
        ar = article.Article(read_id)
        # 如果专栏为公开笔记，则转换为笔记类
        # NOTE: 笔记类的函数与专栏类的函数基本一致
        if ar.is_note():
            ar = ar.turn_to_note()
        # 加载内容
        await ar.fetch_content()
        markdown_path = f'{os.getcwd()}/article.md'
        with open(markdown_path, 'w', encoding='utf8') as f:
            f.write(ar.markdown())
        await bili23.send(Message(f"{GLOBAL_NICKNAME}识别：哔哩哔哩专栏"))
        await bili23.send(Message(MessageSegment(type="file", data={ "file": markdown_path })))
        return
    # 收藏夹识别
    if 'favlist' in url and BILI_SESSDATA != '':
        # https://space.bilibili.com/22990202/favlist?fid=2344812202
        fav_id = re.search(r'favlist\?fid=(\d+)', url).group(1)
        fav_list = (await get_video_favorite_list_content(fav_id))['medias'][:10]
        favs = []
        for fav in fav_list:
            title, cover, intro, link = fav['title'], fav['cover'], fav['intro'], fav['link']
            logger.info(title, cover, intro)
            favs.append(
                [MessageSegment.image(cover),
                 MessageSegment.text(f'🧉 标题：{title}\n📝 简介：{intro}\n🔗 链接：{link}')])
        await bili23.send(f'{GLOBAL_NICKNAME}识别：哔哩哔哩收藏夹，正在为你找出相关链接请稍等...')
        await bili23.send(make_node_segment(bot.self_id, favs))
        return
    # 获取视频信息
    video_match = re.search(r"video/([^?/\s]+)", url, re.IGNORECASE)
    if not video_match:
        await bili23.send("B站链接已识别，但无法从中提取视频编号。")
        return
    video_id = video_match.group(1)
    v = video.Video(video_id, credential=credential)
    video_info = await v.get_info()
    if video_info is None:
        await bili23.send(Message(f"{GLOBAL_NICKNAME}识别：B站，出错，无法获取数据！"))
        return
    video_duration = video_info['duration']
    # 校准 分p 的情况
    page_num = 0
    if 'pages' in video_info:
        # 解析URL
        parsed_url = urlparse(url)
        # 检查是否有查询字符串
        if parsed_url.query:
            # 解析查询字符串中的参数
            query_params = parse_qs(parsed_url.query)
            # 获取指定参数的值，如果参数不存在，则返回None
            page_num = int(query_params.get('p', [1])[0]) - 1
        else:
            page_num = 0
        if 'duration' in video_info['pages'][page_num]:
            video_duration = video_info['pages'][page_num].get('duration', video_info.get('duration'))
        else:
            # 如果索引超出范围，使用 video_info['duration'] 或者其他默认值
            video_duration = video_info.get('duration', 0)
    # 仅保留视频发送；超过时长上限时给出最小提示，避免看起来像机器人无响应
    if video_duration > VIDEO_DURATION_MAXIMUM:
        return await bili23.finish(
            Message(
                f"⚠️ 当前 B 站视频时长 {video_duration // 60} 分钟，"
                f"超过管理员设置的最长时间 {VIDEO_DURATION_MAXIMUM // 60} 分钟，未发送视频。"
            )
        )
    # 获取下载链接
    logger.info(page_num)
    download_url_data = await v.get_download_url(page_index=page_num)
    video_urls, audio_urls, direct_urls = (
        select_bilibili_media_stream_candidates(download_url_data)
    )
    if direct_urls:
        for direct_url in direct_urls:
            if await auto_video_send(event, direct_url):
                return
        await bili23.send("B站视频发送失败。")
        return
    if not video_urls:
        await bili23.send("B站视频下载地址获取失败，未找到可用媒体流。")
        return
    # 下载视频和音频
    path = os.getcwd() + "/" + video_id
    output_path = f"{path}-res.mp4"
    await bili23.send(
        f"已识别 B 站视频，开始下载：{video_info.get('title') or video_id}"
    )
    try:
        downloads = [
            asyncio.create_task(
                download_b_file(
                    video_urls,
                    f"{path}-video.m4s",
                    logger.info,
                ),
                name=f"bilibili_video_{video_id}",
            )
        ]
        if audio_urls:
            downloads.append(
                asyncio.create_task(
                    download_b_file(
                        audio_urls,
                        f"{path}-audio.m4s",
                        logger.info,
                    ),
                    name=f"bilibili_audio_{video_id}",
                )
            )
        try:
            await asyncio.gather(*downloads)
        except BaseException:
            for task in downloads:
                if not task.done():
                    task.cancel()
            await asyncio.gather(*downloads, return_exceptions=True)
            raise
        if audio_urls:
            merged = await merge_file_to_mp4(
                f"{path}-video.m4s",
                f"{path}-audio.m4s",
                output_path,
            )
        else:
            merged = await convert_file_to_mp4(
                f"{path}-video.m4s",
                output_path,
            )
        if not merged or not os.path.exists(output_path):
            await bili23.send(
                "视频下载完成，但 ffmpeg 合并或转码失败，请检查服务器 ffmpeg。"
            )
            return
    except Exception as exc:
        logger.exception(f"B站视频下载失败 video_id={video_id}: {exc}")
        await bili23.send(
            "B站视频下载失败，可能是网络、Cookie、视频权限或接口限制。"
        )
        return
    finally:
        remove_res = remove_files([f"{path}-video.m4s", f"{path}-audio.m4s"])
        logger.info(remove_res)
    # 发送出去
    sent = await auto_video_send(event, output_path)
    if not sent:
        await bili23.send("视频已下载，但发送到群聊失败。")


@resolve_handler
@resolve_controller
async def dy(bot: Bot, event: Event) -> None:
    """
        抖音解析
    :param bot:
    :param event:
    :return:
    """
    # 消息
    msg: str = str(event.message).strip()
    logger.info(msg)
    # 正则匹配
    reg = r"(http:|https:)\/\/v.douyin.com\/[A-Za-z\d._?%&+\-=#]*"
    dou_url = re.search(reg, msg, re.I)[0]
    dou_url_2 = httpx.get(dou_url).headers.get('location')

    # 实况图集临时解决方案，eg.  https://v.douyin.com/iDsVgJKL/
    if "share/slides" in dou_url_2:
        cover, author, title, images = await dou_transfer_other(dou_url)
        # 如果第一个不为None 大概率是成功
        if author is not None:
            await douyin.send(MessageSegment.image(cover) + Message(f"{GLOBAL_NICKNAME}识别：【抖音】\n作者：{author}\n标题：{title}"))
            await send_forward_both(bot, event, make_node_segment(bot.self_id, [MessageSegment.image(url) for url in images]))
        # 截断后续操作
        return
    # logger.error(dou_url_2)
    reg2 = r".*(video|note)\/(\d+)\/(.*?)"
    # 获取到ID
    dou_id = re.search(reg2, dou_url_2, re.I)[2]
    # logger.info(dou_id)
    # 如果没有设置dy的ck就结束，因为获取不到
    douyin_ck = getattr(global_config, "douyin_ck", "")
    if douyin_ck == "":
        logger.error(global_config)
        await douyin.send(Message(f"{GLOBAL_NICKNAME}识别：抖音，无法获取到管理员设置的抖音ck！"))
        return
    # API、一些后续要用到的参数
    headers = {
                  'Accept-Language': 'zh-CN,zh;q=0.8,zh-TW;q=0.7,zh-HK;q=0.5,en-US;q=0.3,en;q=0.2',
                  'referer': f'https://www.douyin.com/video/{dou_id}',
                  'cookie': douyin_ck
              } | COMMON_HEADER
    api_url = DOUYIN_VIDEO.replace("{}", dou_id)
    api_url = generate_x_bogus_url(api_url, headers)  # 如果请求失败直接返回
    async with aiohttp.ClientSession() as session:
        async with session.get(api_url, headers=headers, timeout=10) as response:
            detail = await response.json()
            if detail is None:
                await douyin.send(Message(f"{GLOBAL_NICKNAME}识别：抖音，解析失败！"))
                return
            # 获取信息
            detail = detail['aweme_detail']
            # 判断是图片还是视频
            url_type_code = detail['aweme_type']
            url_type = URL_TYPE_CODE_DICT.get(url_type_code, 'video')
            await douyin.send(Message(f"{GLOBAL_NICKNAME}识别：抖音，{detail.get('desc')}"))
            # 根据类型进行发送
            if url_type == 'video':
                # 识别播放地址
                player_uri = detail.get("video").get("play_addr")['uri']
                player_real_addr = DY_TOUTIAO_INFO.replace("{}", player_uri)
                # 发送视频
                # logger.info(player_addr)
                # await douyin.send(Message(MessageSegment.video(player_addr)))
                await auto_video_send(event, player_real_addr)
            elif url_type == 'image':
                # 无水印图片列表/No watermark image list
                no_watermark_image_list = []
                # 有水印图片列表/With watermark image list
                watermark_image_list = []
                # 遍历图片列表/Traverse image list
                for i in detail['images']:
                    # 无水印图片列表
                    # no_watermark_image_list.append(i['url_list'][0])
                    no_watermark_image_list.append(MessageSegment.image(i['url_list'][0]))
                    # 有水印图片列表
                    # watermark_image_list.append(i['download_url_list'][0])
                # 异步发送
                # logger.info(no_watermark_image_list)
                # imgList = await asyncio.gather([])
                await send_forward_both(bot, event, make_node_segment(bot.self_id, no_watermark_image_list))


@resolve_handler
@resolve_controller
async def tiktok(event: Event) -> None:
    """
        tiktok解析
    :param event:
    :return:
    """
    # 消息
    url: str = str(event.message).strip()

    # 海外服务器判断
    proxy = None if IS_OVERSEA else resolver_proxy

    url_reg = r"(http:|https:)\/\/www.tiktok.com\/[A-Za-z\d._?%&+\-=\/#@]*"
    url_short_reg = r"(http:|https:)\/\/vt.tiktok.com\/[A-Za-z\d._?%&+\-=\/#]*"
    url_short_reg2 = r"(http:|https:)\/\/vm.tiktok.com\/[A-Za-z\d._?%&+\-=\/#]*"

    if "vt.tiktok" in url:
        temp_url = re.search(url_short_reg, url)[0]
        temp_resp = httpx.get(temp_url, follow_redirects=True, proxies=proxy)
        url = temp_resp.url
    elif "vm.tiktok" in url:
        temp_url = re.search(url_short_reg2, url)[0]
        temp_resp = httpx.get(temp_url, headers={ "User-Agent": "facebookexternalhit/1.1" }, follow_redirects=True,
                              proxies=proxy)
        url = str(temp_resp.url)
        # logger.info(url)
    else:
        url = re.search(url_reg, url)[0]
    title = await get_video_title(url, IS_OVERSEA, resolver_proxy, 'tiktok')

    await tik.send(Message(f"{GLOBAL_NICKNAME}识别：TikTok，{title}\n"))

    target_tik_video_path = await download_ytb_video(url, IS_OVERSEA, os.getcwd(), resolver_proxy, 'tiktok')

    await auto_video_send(event, target_tik_video_path)


@resolve_handler
@resolve_controller
async def ac(event: Event) -> None:
    """
        acfun解析
    :param event:
    :return:
    """
    # 消息
    inputMsg: str = str(event.message).strip()

    # 短号处理
    if "m.acfun.cn" in inputMsg:
        inputMsg = f"https://www.acfun.cn/v/ac{re.search(r'ac=([^&?]*)', inputMsg)[1]}"

    url_m3u8s, video_name = parse_url(inputMsg)
    await acfun.send(Message(f"{GLOBAL_NICKNAME}识别：猴山，{video_name}"))
    m3u8_full_urls, ts_names, output_folder_name, output_file_name = parse_m3u8(url_m3u8s)
    # logger.info(output_folder_name, output_file_name)
    await asyncio.gather(*[download_m3u8_videos(url, i) for i, url in enumerate(m3u8_full_urls)])
    merge_ac_file_to_mp4(ts_names, output_file_name)
    # await acfun.send(Message(MessageSegment.video(f"{os.getcwd()}/{output_file_name}")))
    await auto_video_send(event, f"{os.getcwd()}/{output_file_name}")


@resolve_handler
@resolve_controller
async def twitter(bot: Bot, event: Event):
    """
        X解析
    :param bot:
    :param event:
    :return:
    """
    msg: str = str(event.message).strip()
    x_url = re.search(r"https?:\/\/x.com\/[0-9-a-zA-Z_]{1,20}\/status\/([0-9]*)", msg)[0]

    x_url = GENERAL_REQ_LINK.replace("{}", x_url)

    # 内联一个请求
    def x_req(url):
        return httpx.get(url, headers={
            'Accept': 'ext/html,application/xhtml+xml,application/xml;q=0.9,image/avif,image/webp,image/apng,*/*;q=0.8,'
                      'application/signed-exchange;v=b3;q=0.7',
            'Accept-Encoding': 'gzip, deflate',
            'Accept-Language': 'zh-CN,zh;q=0.9',
            'Host': '47.99.158.118',
            'Proxy-Connection': 'keep-alive',
            'Upgrade-Insecure-Requests': '1',
            'Sec-Fetch-User': '?1',
            **COMMON_HEADER
        })

    x_data: object = x_req(x_url).json()['data']

    if x_data is None:
        x_url = x_url + '/photo/1'
        logger.info(x_url)
        x_data = x_req(x_url).json()['data']

    x_url_res = x_data['url']

    await twit.send(Message(f"{GLOBAL_NICKNAME}识别：小蓝鸟学习版"))

    # 海外服务器判断
    proxy = None if IS_OVERSEA else resolver_proxy

    # 图片
    if x_url_res.endswith(".jpg") or x_url_res.endswith(".png"):
        res = await download_img(x_url_res, '', proxy)
    else:
        # 视频
        res = await download_video(x_url_res, proxy)
    aio_task_res = auto_determine_send_type(int(bot.self_id), res)

    # 发送异步后的数据
    await send_forward_both(bot, event, aio_task_res)

    # 清除垃圾
    os.unlink(res)


@resolve_handler
@resolve_controller
async def xiaohongshu(bot: Bot, event: Event):
    """
        小红书解析
    :param event:
    :return:
    """
    msg_url = re.search(r"(http:|https:)\/\/(xhslink|(www\.)xiaohongshu).com\/[A-Za-z\d._?%&+\-=\/#@]*",
                        str(event.message).replace("&amp;", "&").strip())[0]
    # 如果没有设置xhs的ck就结束，因为获取不到
    xhs_ck = getattr(global_config, "xhs_ck", "")
    if xhs_ck == "":
        logger.error(global_config)
        await xhs.send(Message(f"{GLOBAL_NICKNAME}识别内容来自：【小红书】\n无法获取到管理员设置的小红书ck！"))
        return
    # 请求头
    headers = {
                  'accept': 'text/html,application/xhtml+xml,application/xml;q=0.9,image/webp,image/apng,*/*;q=0.8,'
                            'application/signed-exchange;v=b3;q=0.9',
                  'cookie': xhs_ck,
              } | COMMON_HEADER
    if "xhslink" in msg_url:
        msg_url = httpx.get(msg_url, headers=headers, follow_redirects=True).url
        msg_url = str(msg_url)
    xhs_id = re.search(r'/explore/(\w+)', msg_url)
    if not xhs_id:
        xhs_id = re.search(r'/discovery/item/(\w+)', msg_url)
    if not xhs_id:
        xhs_id = re.search(r'source=note&noteId=(\w+)', msg_url)
    xhs_id = xhs_id[1]
    # 解析 URL 参数
    parsed_url = urlparse(msg_url)
    params = parse_qs(parsed_url.query)
    # 提取 xsec_source 和 xsec_token
    xsec_source = params.get('xsec_source', [None])[0] or "pc_feed"
    xsec_token = params.get('xsec_token', [None])[0]

    html = httpx.get(f'{XHS_REQ_LINK}{xhs_id}?xsec_source={xsec_source}&xsec_token={xsec_token}', headers=headers).text
    # response_json = re.findall('window.__INITIAL_STATE__=(.*?)</script>', html)[0]
    try:
        response_json = re.findall('window.__INITIAL_STATE__=(.*?)</script>', html)[0]
    except IndexError:
        await xhs.send(
            Message(f"{GLOBAL_NICKNAME}识别内容来自：【小红书】\n当前ck已失效，请联系管理员重新设置的小红书ck！"))
        return
    response_json = response_json.replace("undefined", "null")
    response_json = json.loads(response_json)
    note_data = response_json['note']['noteDetailMap'][xhs_id]['note']
    type = note_data['type']
    note_title = note_data['title']
    note_desc = note_data['desc']
    await xhs.send(Message(
        f"{GLOBAL_NICKNAME}识别：小红书，{note_title}\n{note_desc}"))

    aio_task = []
    if type == 'normal':
        image_list = note_data['imageList']
        # 批量下载
        async with aiohttp.ClientSession() as session:
            for index, item in enumerate(image_list):
                aio_task.append(asyncio.create_task(
                    download_img(item['urlDefault'], f'{os.getcwd()}/{str(index)}.jpg', session=session)))
            links_path = await asyncio.gather(*aio_task)
    elif type == 'video':
        # 这是一条解析有水印的视频
        logger.info(note_data['video'])

        video_url = note_data['video']['media']['stream']['h264'][0]['masterUrl']

        # ⚠️ 废弃，解析无水印视频video.consumer.originVideoKey
        # video_url = f"http://sns-video-bd.xhscdn.com/{note_data['video']['consumer']['originVideoKey']}"
        path = await download_video(video_url)
        # await xhs.send(Message(MessageSegment.video(path)))
        await auto_video_send(event, path)
        return
    # 发送图片
    links = make_node_segment(bot.self_id,
                              [MessageSegment.image(f"file://{link}") for link in links_path])
    # 发送异步后的数据
    await send_forward_both(bot, event, links)
    # 清除图片
    for temp in links_path:
        os.unlink(temp)


@resolve_handler
@resolve_controller
async def youtube(bot: Bot, event: Event):
    msg_url = re.search(
        r"(?:https?:\/\/)?(www\.)?youtube\.com\/[A-Za-z\d._?%&+\-=\/#]*|(?:https?:\/\/)?youtu\.be\/[A-Za-z\d._?%&+\-=\/#]*",
        str(event.message).strip())[0]

    # 海外服务器判断
    proxy = None if IS_OVERSEA else resolver_proxy

    title = await get_video_title(msg_url, IS_OVERSEA, proxy)

    await y2b.send(Message(f"{GLOBAL_NICKNAME}识别：油管，{title}\n"))

    target_ytb_video_path = await download_ytb_video(msg_url, IS_OVERSEA, os.getcwd(), proxy)

    await auto_video_send(event, target_ytb_video_path)


@resolve_handler
@resolve_controller
async def netease(bot: Bot, event: Event):
    message = str(event.message)
    # 识别短链接
    if "163cn.tv" in message:
        message = re.search(r"(http:|https:)\/\/163cn\.tv\/([a-zA-Z0-9]+)", message).group(0)
        message = str(httpx.head(message, follow_redirects=True).url)

    ncm_id = re.search(r"id=(\d+)", message).group(1)
    if ncm_id is None:
        await ncm.finish(Message(f"❌ {GLOBAL_NICKNAME}识别：网易云，获取链接失败"))
    # 拼接获取信息的链接
    # ncm_detail_url = f'{NETEASE_API_CN}/song/detail?ids={ncm_id}'
    # ncm_detail_resp = httpx.get(ncm_detail_url, headers=COMMON_HEADER)
    # # 获取歌曲名
    # ncm_song = ncm_detail_resp.json()['songs'][0]
    # ncm_title = f'{ncm_song["name"]}-{ncm_song["ar"][0]["name"]}'.replace(r'[\/\?<>\\:\*\|".… ]', "")

    # 对接临时接口
    ncm_api_url = NETEASE_TEMP_API.replace("{}", ncm_id)
    try:
        ncm_vip_resp = httpx.get(ncm_api_url, headers=COMMON_HEADER, timeout=15)
        ncm_vip_resp.raise_for_status()
    except httpx.HTTPError as exc:
        logger.warning(f"[nonebot-plugin-resolver][netease] 临时接口请求失败: {exc}")
        await ncm.send(Message(f"❌ {GLOBAL_NICKNAME}识别：网易云，临时接口请求失败，请稍后再试"))
        return

    try:
        ncm_vip_data = ncm_vip_resp.json()
    except ValueError:
        preview = ncm_vip_resp.text[:120].replace("\n", " ").strip()
        logger.warning(
            f"[nonebot-plugin-resolver][netease] 临时接口返回非 JSON 内容: "
            f"status={ncm_vip_resp.status_code}, body={preview!r}"
        )
        await ncm.send(Message(f"❌ {GLOBAL_NICKNAME}识别：网易云，临时接口返回异常，请稍后再试"))
        return

    if not isinstance(ncm_vip_data, dict):
        logger.warning(
            f"[nonebot-plugin-resolver][netease] 临时接口返回了非对象 JSON: {type(ncm_vip_data).__name__}"
        )
        await ncm.send(Message(f"❌ {GLOBAL_NICKNAME}识别：网易云，临时接口数据异常，请稍后再试"))
        return

    missing_fields = [
        field_name
        for field_name in ("music_url", "cover", "singer", "title")
        if not str(ncm_vip_data.get(field_name) or "").strip()
    ]
    if missing_fields:
        logger.warning(
            f"[nonebot-plugin-resolver][netease] 临时接口缺少关键字段: {missing_fields}, data={ncm_vip_data}"
        )
        await ncm.send(Message(f"❌ {GLOBAL_NICKNAME}识别：网易云，临时接口数据不完整，请稍后再试"))
        return

    ncm_url = ncm_vip_data["music_url"]
    ncm_cover = ncm_vip_data["cover"]
    ncm_singer = ncm_vip_data["singer"]
    ncm_title = ncm_vip_data["title"]
    await ncm.send(Message(
        [MessageSegment.image(ncm_cover), MessageSegment.text(f'{GLOBAL_NICKNAME}识别：网易云音乐，{ncm_title}-{ncm_singer}')]))
    # 下载音频文件后会返回一个下载路径
    ncm_music_path = await download_audio(ncm_url)
    # 发送语音
    await ncm.send(Message(MessageSegment.record(ncm_music_path)))
    # 发送群文件
    await upload_both(bot, event, ncm_music_path, f'{ncm_title}-{ncm_singer}.{ncm_music_path.split(".")[-1]}')
    if os.path.exists(ncm_music_path):
        os.unlink(ncm_music_path)


@resolve_handler
@resolve_controller
async def kugou(bot: Bot, event: Event):
    message = str(event.message)
    # logger.info(message)
    reg1 = r"https?://.*?kugou\.com.*?(?=\s|$|\n)"
    reg2 = r'jumpUrl":\s*"(https?:\\/\\/[^"]+)"'
    reg3 = r'jumpUrl":\s*"(https?://[^"]+)"'
    # 处理卡片问题
    if 'com.tencent.structmsg' in message:
        match = re.search(reg2, message)
        if match:
            get_url = match.group(1)
        else:
            match = re.search(reg3, message)
            if match:
                get_url = match.group(1)
            else:
                await kg.send(Message(f"{GLOBAL_NICKNAME}\n来源：【酷狗音乐】\n获取链接失败"))
                get_url = None
                return
        if get_url:
            url = json.loads('"' + get_url + '"')
    else:
        match = re.search(reg1, message)
        url = match.group()

        # 使用 httpx 获取 URL 的标题
    response = httpx.get(url, follow_redirects=True)
    if response.status_code == 200:
        title = response.text
        get_name = r"<title>(.*?)_高音质在线试听"
        name = re.search(get_name, title)
        if name:
            kugou_title = name.group(1)  # 只输出歌曲名和歌手名的部分
            kugou_vip_data = httpx.get(f"{KUGOU_TEMP_API.replace('{}', kugou_title)}", headers=COMMON_HEADER).json()
            # logger.info(kugou_vip_data)
            kugou_url = kugou_vip_data.get('music_url')
            kugou_cover = kugou_vip_data.get('cover')
            kugou_name = kugou_vip_data.get('title')
            kugou_singer = kugou_vip_data.get('singer')
            await kg.send(Message(
                [MessageSegment.image(kugou_cover),
                 MessageSegment.text(f'{GLOBAL_NICKNAME}\n来源：【酷狗音乐】\n歌曲：{kugou_name}-{kugou_singer}')]))
            # 下载音频文件后会返回一个下载路径
            kugou_music_path = await download_audio(kugou_url)
            # 发送语音
            await kg.send(Message(MessageSegment.record(kugou_music_path)))
            # 发送群文件
            await upload_both(bot, event, kugou_music_path,
                              f'{kugou_name}-{kugou_singer}.{kugou_music_path.split(".")[-1]}')
            if os.path.exists(kugou_music_path):
                os.unlink(kugou_music_path)
        else:
            await kg.send(Message(f"{GLOBAL_NICKNAME}\n来源：【酷狗音乐】\n不支持当前外链，请重新分享再试"))
    else:
        await kg.send(Message(f"{GLOBAL_NICKNAME}\n来源：【酷狗音乐】\n获取链接失败"))


@resolve_handler
@resolve_controller
async def wb(bot: Bot, event: Event):
    message = str(event.message)
    weibo_id = None
    reg = r'(jumpUrl|qqdocurl)": ?"(.*?)"'

    # 处理卡片问题
    if 'com.tencent.structmsg' or 'com.tencent.miniapp' in message:
        match = re.search(reg, message)
        print(match)
        if match:
            get_url = match.group(2)
            print(get_url)
            if get_url:
                message = json.loads('"' + get_url + '"')
    else:
        message = message
    # logger.info(message)
    # 判断是否包含 "m.weibo.cn"
    if "m.weibo.cn" in message:
        # https://m.weibo.cn/detail/4976424138313924
        match = re.search(r'(?<=detail/)[A-Za-z\d]+', message) or re.search(r'(?<=m.weibo.cn/)[A-Za-z\d]+/[A-Za-z\d]+',
                                                                            message)
        weibo_id = match.group(0) if match else None

    # 判断是否包含 "weibo.com/tv/show" 且包含 "mid="
    elif "weibo.com/tv/show" in message and "mid=" in message:
        # https://weibo.com/tv/show/1034:5007449447661594?mid=5007452630158934
        match = re.search(r'(?<=mid=)[A-Za-z\d]+', message)
        if match:
            weibo_id = mid2id(match.group(0))

    # 判断是否包含 "weibo.com"
    elif "weibo.com" in message:
        # https://weibo.com/1707895270/5006106478773472
        match = re.search(r'(?<=weibo.com/)[A-Za-z\d]+/[A-Za-z\d]+', message)
        weibo_id = match.group(0) if match else None

    # 无法获取到id则返回失败信息
    if not weibo_id:
        await weibo.finish(Message("解析失败：无法获取到wb的id"))
    # 最终获取到的 id
    weibo_id = weibo_id.split("/")[1] if "/" in weibo_id else weibo_id
    logger.info(weibo_id)
    # 请求数据
    resp = httpx.get(WEIBO_SINGLE_INFO.replace('{}', weibo_id), headers={
                                                                            "accept": "text/html,application/xhtml+xml,application/xml;q=0.9,image/avif,image/webp,image/apng,*/*;q=0.8,application/signed-exchange;v=b3;q=0.9",
                                                                            "cookie": "_T_WM=40835919903; WEIBOCN_FROM=1110006030; MLOGIN=0; XSRF-TOKEN=4399c8",
                                                                            "Referer": f"https://m.weibo.cn/detail/{id}",
                                                                        } | COMMON_HEADER).json()
    weibo_data = resp['data']
    logger.info(weibo_data)
    text, status_title, source, region_name, pics, page_info = (weibo_data.get(key, None) for key in
                                                                ['text', 'status_title', 'source', 'region_name',
                                                                 'pics', 'page_info'])
    # 发送消息
    await weibo.send(
        Message(
            f"{GLOBAL_NICKNAME}识别：微博，{re.sub(r'<[^>]+>', '', text)}\n{status_title}\n{source}\t{region_name if region_name else ''}"))
    if pics:
        pics = map(lambda x: x['url'], pics)
        download_img_funcs = [asyncio.create_task(download_img(item, '', headers={
                                                                                     "Referer": "http://blog.sina.com.cn/"
                                                                                 } | COMMON_HEADER)) for item in pics]
        links_path = await asyncio.gather(*download_img_funcs)
        # 发送图片
        links = make_node_segment(bot.self_id,
                                  [MessageSegment.image(f"file://{link}") for link in links_path])
        # 发送异步后的数据
        await send_forward_both(bot, event, links)
        # 清除图片
        for temp in links_path:
            os.unlink(temp)
    if page_info:
        video_url = page_info.get('urls', '').get('mp4_720p_mp4', '') or page_info.get('urls', '').get('mp4_hd_mp4', '')
        if video_url:
            path = await download_video(video_url, ext_headers={
                "accept": "text/html,application/xhtml+xml,application/xml;q=0.9,image/avif,image/webp,image/apng,*/*;q=0.8,application/signed-exchange;v=b3;q=0.9",
                "referer": "https://weibo.com/"
            })
            await auto_video_send(event, path)


def auto_determine_send_type(user_id: int, task: str):
    """
        判断是视频还是图片然后发送最后删除，函数在 twitter 这类可以图、视频混合发送的媒体十分有用
    :param user_id:
    :param task:
    :return:
    """
    if task.endswith("jpg") or task.endswith("png"):
        return MessageSegment.node_custom(user_id=user_id, nickname=GLOBAL_NICKNAME,
                                          content=Message(MessageSegment.image(task)))
    elif task.endswith("mp4"):
        return MessageSegment.node_custom(user_id=user_id, nickname=GLOBAL_NICKNAME,
                                          content=Message(MessageSegment.video(task)))


def make_node_segment(user_id, segments: Union[MessageSegment, List]) -> Union[
    MessageSegment, Iterable[MessageSegment]]:
    """
        将消息封装成 Segment 的 Node 类型，可以传入单个也可以传入多个，返回一个封装好的转发类型
    :param user_id: 可以通过event获取
    :param segments: 一般为 MessageSegment.image / MessageSegment.video / MessageSegment.text
    :return:
    """
    if isinstance(segments, list):
        return [MessageSegment.node_custom(user_id=user_id, nickname=GLOBAL_NICKNAME,
                                           content=Message(segment)) for segment in segments]
    return MessageSegment.node_custom(user_id=user_id, nickname=GLOBAL_NICKNAME,
                                      content=Message(segments))


def _record_group_ai_output(group_id: int, message, message_result=None, *, self_id=None) -> None:
    try:
        from src.services._ai.message_bridge import record_group_output

        record_group_output(
            group_id, message, message_result=message_result, self_id=self_id,
        )
    except Exception:
        return


async def send_forward_both(bot: Bot, event: Event, segments: Union[MessageSegment, List]) -> None:
    """
        自动判断message是 List 还是单个，然后发送{转发}，允许发送群和个人
    :param bot:
    :param event:
    :param segments:
    :return:
    """
    if isinstance(event, GroupMessageEvent):
        message_result = await bot.send_group_forward_msg(group_id=event.group_id,
                                                          messages=segments)
        _record_group_ai_output(
            event.group_id, segments, message_result, self_id=event.self_id,
        )
    else:
        await bot.send_private_forward_msg(user_id=event.user_id,
                                           messages=segments)


async def send_both(bot: Bot, event: Event, segments: MessageSegment) -> None:
    """
        自动判断message是 List 还是单个，发送{单个消息}，允许发送群和个人
    :param bot:
    :param event:
    :param segments:
    :return:
    """
    if isinstance(event, GroupMessageEvent):
        message = Message(segments)
        message_result = await bot.send_group_msg(group_id=event.group_id,
                                                  message=message)
        _record_group_ai_output(
            event.group_id, message, message_result, self_id=event.self_id,
        )
    elif isinstance(event, PrivateMessageEvent):
        await bot.send_private_msg(user_id=event.user_id,
                                   message=Message(segments))


async def upload_both(bot: Bot, event: Event, file_path: str, name: str) -> None:
    """
        上传文件，不限于群和个人
    :param bot:
    :param event:
    :param file_path:
    :param name:
    :return:
    """
    if isinstance(event, GroupMessageEvent):
        # 上传群文件
        await bot.upload_group_file(
            group_id=event.group_id,
            file=file_path,
            name=name,
            _timeout=300,
        )
    elif isinstance(event, PrivateMessageEvent):
        # 上传私聊文件
        await bot.upload_private_file(
            user_id=event.user_id,
            file=file_path,
            name=name,
            _timeout=300,
        )


def get_id_both(event: Event):
    if isinstance(event, GroupMessageEvent):
        return event.group_id
    elif isinstance(event, PrivateMessageEvent):
        return event.user_id


def _contains_video_segment(payload) -> bool:
    if isinstance(payload, str):
        return "[CQ:video" in payload
    if isinstance(payload, MessageSegment):
        return payload.type == "video"
    if isinstance(payload, Message):
        return any(segment.type == "video" for segment in payload)
    if isinstance(payload, dict):
        segment_type = payload.get("type")
        if segment_type == "video":
            return True
        if segment_type:
            return False
        for key in ("message", "content"):
            if key in payload and _contains_video_segment(payload[key]):
                return True
        return False
    if isinstance(payload, (list, tuple)):
        return any(_contains_video_segment(item) for item in payload)
    return False


def _iter_history_messages(payload):
    if isinstance(payload, dict):
        messages = payload.get("messages")
        if isinstance(messages, list):
            return messages
    return payload if isinstance(payload, list) else []


async def _wait_for_group_video_delivery(
    bot: Bot,
    *,
    group_id: int,
    self_id: int,
    sent_after: int,
    timeout: float = 35.0,
) -> bool:
    deadline = time.monotonic() + timeout
    payloads = (
        {"group_id": group_id, "count": 8},
        {"group_id": group_id, "message_seq": 0, "count": 8},
        {"group_id": group_id, "message_seq": -1, "count": 8},
    )
    while time.monotonic() < deadline:
        for query in payloads:
            try:
                history = await bot.call_api(
                    "get_group_msg_history",
                    **query,
                )
            except Exception:
                continue
            for item in reversed(_iter_history_messages(history)):
                if not isinstance(item, dict):
                    continue
                sender = item.get("sender") if isinstance(item.get("sender"), dict) else {}
                sender_id = (
                    item.get("user_id")
                    or item.get("sender_id")
                    or sender.get("user_id")
                )
                try:
                    if int(sender_id or 0) != int(self_id):
                        continue
                    message_time = int(item.get("time") or 0)
                except (TypeError, ValueError):
                    continue
                if message_time <= 0 or message_time < sent_after:
                    continue
                message = item.get("message", item.get("content"))
                if _contains_video_segment(message):
                    return True
        await asyncio.sleep(1.5)
    return False


async def stage_video_for_onebot(data_path: str) -> str:
    source_path = Path(data_path)
    if not source_path.is_file():
        raise FileNotFoundError(f"视频文件不存在: {source_path}")
    RESOLVER_SHARED_VIDEO_DIR.mkdir(parents=True, exist_ok=True)
    target_path = RESOLVER_SHARED_VIDEO_DIR / (
        f"{uuid.uuid4().hex}{source_path.suffix.lower() or '.mp4'}"
    )
    try:
        await asyncio.to_thread(shutil.copyfile, source_path, target_path)
        target_path.chmod(0o644)
    except Exception:
        target_path.unlink(missing_ok=True)
        raise
    return str(target_path)


class _ResolverConfirmationGroup:
    """确认层需要的最小群适配器，只在无法取得正式群上下文时兜底。"""

    def __init__(self, bot: Bot, event: Event, group_id: int):
        self.bot = bot
        self.event = event
        self.group_id = group_id

    async def send_msg(self, message):
        sender = getattr(self.bot, "send_group_msg", None)
        if callable(sender):
            return await sender(group_id=self.group_id, message=message)
        return await self.bot.send(self.event, message)

    async def delete_msg(self, message_id: int):
        return await self.bot.delete_msg(message_id=message_id)


def _confirmation_group(event: Event):
    group_id = getattr(event, "group_id", None)
    if not group_id:
        return None
    try:
        from src.support.group import group_context_factory

        group = group_context_factory.get_group(
            int(group_id),
            self_id=getattr(event, "self_id", None),
        )
        if callable(getattr(group, "send_msg", None)):
            return group
    except Exception as exc:
        logger.debug(f"解析视频上传确认群上下文失败: {type(exc).__name__}")
    try:
        bot = current_bot.get(None)
    except Exception:
        bot = None
    if bot is None:
        return None
    return _ResolverConfirmationGroup(bot, event, int(group_id))


def _is_group_public_file_upload(event: Event) -> bool:
    if isinstance(event, GroupMessageEvent):
        return True
    return (
        getattr(event, "message_type", None) != "private"
        and getattr(event, "group_id", None) is not None
    )


async def _confirm_large_group_file(
    event: Event,
    *,
    file_name: str,
    file_size_mb: int,
) -> bool:
    group = _confirmation_group(event)
    if group is None:
        return False
    from src.support.authorization import confirm

    preview = (
        f"群 {getattr(event, 'group_id', 0)} · 操作者 {getattr(event, 'user_id', 0)}\n"
        f"解析文件 {file_size_mb} MB 超过 {VIDEO_MAX_MB} MB，"
        f"将上传到群文件：{file_name}"
    )
    return bool(
        await confirm(
            group,
            event,
            "上传大型视频到群文件",
            preview,
            timeout=300,
        )
    )


async def auto_video_send(event: Event, data_path: str) -> bool:
    """
    自动判断视频类型并进行发送，支持群发和私发
    :param event:
    :param data_path:
    :return:
    """
    cleanup_paths: set[str] = set()
    shared_path = ""
    try:
        bot: Bot = cast(Bot, current_bot.get())

        # 如果data以"http"开头，先下载视频
        if data_path is not None and data_path.startswith("http"):
            data_path = await download_video(data_path)
        cleanup_paths.add(str(data_path))

        shared_path = await stage_video_for_onebot(data_path)
        cleanup_paths.add(shared_path)
        # 检测文件大小
        file_size_in_mb = get_file_size_mb(shared_path)
        # 如果视频大于 100 MB 自动转换为群文件
        if file_size_in_mb > VIDEO_MAX_MB:
            if _is_group_public_file_upload(event):
                if not await _confirm_large_group_file(
                    event,
                    file_name=Path(shared_path).name,
                    file_size_mb=file_size_in_mb,
                ):
                    return False
            fallback_notice = Message(
                f"当前解析文件 {file_size_in_mb} MB 大于 {VIDEO_MAX_MB} MB，尝试改用文件方式发送，请稍等..."
            )
            await bot.send(event, fallback_notice)
            if isinstance(event, GroupMessageEvent):
                _record_group_ai_output(
                    event.group_id, fallback_notice, self_id=event.self_id,
                )
                _record_group_ai_output(
                    event.group_id,
                    MessageSegment.video(f"file://{data_path}"),
                    self_id=event.self_id,
                )
            await upload_both(
                bot,
                event,
                shared_path,
                Path(shared_path).name,
            )
            return True
        # 根据事件类型发送不同的消息
        video_uri = Path(shared_path).resolve().as_uri()
        sent_after = int(time.time()) - 3
        try:
            await send_both(
                bot,
                event,
                MessageSegment.video(video_uri),
            )
        except Exception:
            if isinstance(event, GroupMessageEvent) and await _wait_for_group_video_delivery(
                bot,
                group_id=event.group_id,
                self_id=int(event.self_id),
                sent_after=sent_after,
            ):
                logger.warning("视频发送回执异常，但群历史已确认视频送达")
                return True
            raise
        return True
    except Exception as e:
        logger.error(f"解析发送出现错误，具体为\n{e}")
        return False
    finally:
        for path in cleanup_paths:
            try:
                os.unlink(path)
            except OSError:
                pass
            try:
                os.unlink(path + '.jpg')
            except OSError:
                pass


RESOLVER_MESSAGE_ROUTES: tuple[tuple[re.Pattern[str], object, bool], ...] = (
    (re.compile(r"(bilibili\.com|b23\.tv|bili2233\.cn|(?:^|\b)BV[0-9a-zA-Z]{10}(?:\b|$))", re.IGNORECASE), bilibili, True),
    (re.compile(r"(v\.douyin\.com)", re.IGNORECASE), dy, True),
    (re.compile(r"(www\.tiktok\.com|vt\.tiktok\.com|vm\.tiktok\.com)", re.IGNORECASE), tiktok, False),
    (re.compile(r"(acfun\.cn)", re.IGNORECASE), ac, False),
    (re.compile(r"(x\.com)", re.IGNORECASE), twitter, True),
    (re.compile(r"(xhslink\.com|xiaohongshu\.com)", re.IGNORECASE), xiaohongshu, True),
    (re.compile(r"(youtube\.com|youtu\.be)", re.IGNORECASE), youtube, True),
    (re.compile(r"(music\.163\.com|163cn\.tv)", re.IGNORECASE), netease, True),
    (re.compile(r"(weibo\.com|m\.weibo\.cn)", re.IGNORECASE), wb, True),
    (re.compile(r"(kugou\.com)", re.IGNORECASE), kugou, True),
)


async def dispatch_resolver_message(
    bot: Bot,
    event: Event,
    message_text: str | None = None,
) -> bool:
    candidate = _normalize_shared_text(
        message_text
        if message_text is not None
        else getattr(event, "message", "")
    ).strip()
    if not candidate:
        return False

    original_message = getattr(event, "message", None)
    if message_text is not None:
        setattr(event, "message", Message(candidate))

    try:
        for pattern, handler, needs_bot in RESOLVER_MESSAGE_ROUTES:
            if not pattern.search(candidate):
                continue
            try:
                if needs_bot:
                    await handler(bot=bot, event=event)
                else:
                    await handler(event=event)
            except FinishedException:
                return True
            except Exception as exc:
                logger.exception(
                    f"[nonebot-plugin-resolver] 解析器 {getattr(handler, '__name__', 'unknown')} 执行失败: {exc}"
                )
                return False
            return True
    finally:
        if message_text is not None and original_message is not None:
            setattr(event, "message", original_message)

    return False
