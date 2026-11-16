# 文字默认与语音回复

新群、新私聊默认发送文字。2026-11-17 的迁移也将既有群、私聊统一重置为文字；配置中的 `_text_reply_defaults_v1` 标记保证只迁移一次，用户之后重新开启语音会被保留。

- 群聊：管理员在 `/设置 → 更多设置 → 语音` 开启，或使用 `/语音开关`。
- 私聊：`/开启语音`、`/关闭语音`；`/语音开关` 切换当前用户的选项。星号前缀同样适用。
- `/说 内容` 是明确的单次朗读请求，不改变后续聊天的回复方式。

本地语音先通过现有 Edge TTS 生成音频，再交给 NapCat 转为 QQ Silk。语音生成失败或发送失败都会改发本次文字答案；语音发送成功不重复发送文字。腾讯角色语音通过当前 OneBot 的 `send_group_ai_record` 调用，仅适用于 QQ 群接口，不能把私聊 QQ 号作为群号发送。

## NapCat 转码修复

当前线上 NapCat 4.18.42 安装包包含可用的 Native Addon，但基础镜像的 `/app/entrypoint.sh` 强制设置 `FFMPEG_PATH=/usr/bin/ffmpeg`，导致绕过 Native Addon，使用不支持 `ntsilk_s16le` 的系统 FFmpeg。

`scripts/napcat-native-audio.Dockerfile` 基于现有本地 NapCat 镜像，只移除这条强制覆盖，恢复安装包自带的转码模块；不改变 QQ 数据、OneBot 配置或软件版本，不引入 Python 语音编码依赖。

在已有基础镜像的服务器上构建：

```sh
docker build -f scripts/napcat-native-audio.Dockerfile -t napcat-local:v4.18.42-native-audio .
```

将 NapCat 自己的 Compose 配置中的 `image` 更新到修复镜像后重建该容器，保留原有挂载、环境和网络。启动日志应出现 `使用 Native Addon 适配器`。不要通过安装普通 FFmpeg 后继续强制覆盖来替代原生 Silk 支持。

验证包含：旧配置迁移幂等、群与私聊默认值、私聊语音开关、发送失败补发文字、成功不重复交付，以及真实 TTS 音频转换为带 `#!SILK_V3` 头的有效音频。自动验证使用隔离数据和模拟 QQ 发送，不向真实群试发消息。
