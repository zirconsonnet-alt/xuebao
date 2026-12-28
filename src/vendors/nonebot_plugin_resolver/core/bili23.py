import asyncio
import os
import platform
import subprocess

import aiofiles
import shutil
import httpx
from nonebot import logger

from ..constants import BILIBILI_HEADER


async def is_ffmpeg_installed():
    """检查ffmpeg是否安装"""

    # 检查ffmpeg是否在环境变量中
    ffmpeg_path = shutil.which('ffmpeg')
    if ffmpeg_path:
        return True
    
    # 如果仍然未找到，尝试异步调用ffmpeg命令
    try:
        # 根据操作系统选择合适的命令
        if platform.system() == "Windows":
            process = await asyncio.create_subprocess_exec(
                'ffmpeg', '-version',
                stdout=asyncio.subprocess.DEVNULL,
                stderr=asyncio.subprocess.DEVNULL
            )
        else:
            process = await asyncio.create_subprocess_exec(
                'ffmpeg', '-version',
                stdout=asyncio.subprocess.DEVNULL,
                stderr=asyncio.subprocess.DEVNULL
            )
        await process.wait()
        if process.returncode == 0:
            return True
    except FileNotFoundError:
        pass
    except Exception as e:
        logger.warning(f"检查ffmpeg时发生错误: {e}")

    return False

def _content_range_total(value) -> int:
    try:
        _, _, total = str(value or "").partition("/")
        return int(total) if total.isdigit() else 0
    except (TypeError, ValueError):
        return 0


async def download_b_file(url, full_file_name, progress_callback):
    """
        下载视频文件和音频文件。支持同一媒体的多个备用源和断点续传。
    :param url: 单个 URL，或按优先级排列的 URL 列表
    :param full_file_name:
    :param progress_callback:
    :return:
    """
    urls = [url] if isinstance(url, str) else list(url or [])
    urls = list(dict.fromkeys(str(item).strip() for item in urls if str(item).strip()))
    if not urls:
        raise RuntimeError("B站媒体下载失败: 没有可用下载地址")

    last_error = None
    for source_index, source_url in enumerate(urls):
        for attempt in range(3):
            resume_offset = 0
            try:
                if os.path.exists(full_file_name):
                    resume_offset = os.path.getsize(full_file_name)
                headers = dict(BILIBILI_HEADER)
                headers["Accept-Encoding"] = "identity"
                if resume_offset > 0:
                    headers["Range"] = f"bytes={resume_offset}-"

                async with httpx.AsyncClient(
                    transport=httpx.AsyncHTTPTransport(local_address="0.0.0.0"),
                    follow_redirects=True,
                    timeout=httpx.Timeout(60.0, connect=20.0),
                ) as client:
                    async with client.stream(
                        "GET",
                        source_url,
                        headers=headers,
                    ) as resp:
                        if resp.status_code == 416 and resume_offset > 0:
                            raise IOError("服务器拒绝了断点续传范围")
                        resp.raise_for_status()
                        if resp.status_code == 206:
                            content_length = int(
                                resp.headers.get("content-length", 0) or 0
                            )
                            total_len = _content_range_total(
                                resp.headers.get("content-range")
                            ) or (resume_offset + content_length)
                            write_mode = "ab"
                            current_len = resume_offset
                        else:
                            resume_offset = 0
                            total_len = int(
                                resp.headers.get("content-length", 0) or 0
                            )
                            write_mode = "wb"
                            current_len = 0
                        if total_len <= 0:
                            raise IOError("响应缺少媒体文件长度信息")

                        async with aiofiles.open(full_file_name, write_mode) as f:
                            async for chunk in resp.aiter_bytes():
                                current_len += len(chunk)
                                await f.write(chunk)
                                if total_len > 0:
                                    progress_callback(
                                        "下载进度："
                                        f"{round(min(current_len / total_len, 1.0), 3)}"
                                    )
                        final_len = os.path.getsize(full_file_name)
                        if total_len > 0 and final_len != total_len:
                            raise IOError(
                                f"下载长度不完整: {final_len}/{total_len}"
                            )
                        return full_file_name
            except Exception as exc:
                last_error = exc
                if attempt < 2:
                    progress_callback(
                        f"下载中断，尝试断点续传（{attempt + 2}/3）"
                    )
                    continue
                try:
                    os.remove(full_file_name)
                except OSError:
                    pass
        if source_index + 1 < len(urls):
            progress_callback(
                f"媒体源 {source_index + 1}/{len(urls)} 不可用，切换备用源"
            )
    raise RuntimeError(
        f"B站媒体下载失败，已尝试 {len(urls)} 个媒体源: {last_error}"
    ) from last_error


async def merge_file_to_mp4(v_full_file_name: str, a_full_file_name: str, output_file_name: str, log_output: bool = False):
    """
    合并视频文件和音频文件
    :param v_full_file_name: 视频文件路径
    :param a_full_file_name: 音频文件路径
    :param output_file_name: 输出文件路径
    :param log_output: 是否显示 ffmpeg 输出日志，默认忽略
    :return:
    """
    logger.info(f'正在合并：{output_file_name}')

    # 检查 ffmpeg 是否安装
    if not await is_ffmpeg_installed():
        logger.error('ffmpeg 未安装，请先安装 ffmpeg 并配置环境变量。可参考插件主页说明。')
        return False

    # 构建 ffmpeg 命令
    command = f'ffmpeg -y -i "{v_full_file_name}" -i "{a_full_file_name}" -c copy "{output_file_name}"'
    stdout = None if log_output else subprocess.DEVNULL
    stderr = None if log_output else subprocess.DEVNULL

    if platform.system() == "Windows":
        # Windows 下使用 run_in_executor
        loop = asyncio.get_event_loop()
        return_code = await loop.run_in_executor(
            None,
            lambda: subprocess.call(command, shell=True, stdout=stdout, stderr=stderr)
        )
    else:
        # 其他平台使用 create_subprocess_shell
        process = await asyncio.create_subprocess_shell(
            command,
            shell=True,
            stdout=stdout,
            stderr=stderr
        )
        return_code = await process.wait()
    return return_code == 0


async def convert_file_to_mp4(video_file_name: str, output_file_name: str) -> bool:
    if not await is_ffmpeg_installed():
        return False
    command = (
        f'ffmpeg -y -i "{video_file_name}" '
        f'-c copy "{output_file_name}"'
    )
    if platform.system() == "Windows":
        loop = asyncio.get_event_loop()
        return_code = await loop.run_in_executor(
            None,
            lambda: subprocess.call(
                command,
                shell=True,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
            ),
        )
    else:
        process = await asyncio.create_subprocess_shell(
            command,
            shell=True,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )
        return_code = await process.wait()
    return return_code == 0


def extra_bili_info(video_info):
    """
        格式化视频信息
    """
    video_state = video_info['stat']
    video_like, video_coin, video_favorite, video_share, video_view, video_danmaku, video_reply = video_state['like'], \
        video_state['coin'], video_state['favorite'], video_state['share'], video_state['view'], video_state['danmaku'], \
        video_state['reply']

    video_data_map = {
        "点赞": video_like,
        "硬币": video_coin,
        "收藏": video_favorite,
        "分享": video_share,
        "总播放量": video_view,
        "弹幕数量": video_danmaku,
        "评论": video_reply
    }

    video_info_result = ""
    for key, value in video_data_map.items():
        if int(value) > 10000:
            formatted_value = f"{value / 10000:.1f}万"
        else:
            formatted_value = value
        video_info_result += f"{key}: {formatted_value} | "

    return video_info_result
