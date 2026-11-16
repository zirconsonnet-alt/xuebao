ARG NAPCAT_BASE_IMAGE=napcat-local:v4.18.42-archive-20261116
FROM ${NAPCAT_BASE_IMAGE}

# 系统 FFmpeg 不支持 QQ 的 Silk 编码；使用此版本安装包自带的 Native Addon。
RUN test "$(grep -c '^export FFMPEG_PATH=/usr/bin/ffmpeg$' /app/entrypoint.sh)" = 1 \
    && sed -i '/^export FFMPEG_PATH=\/usr\/bin\/ffmpeg$/d' /app/entrypoint.sh \
    && test -s /app/napcat/native/ffmpeg/ffmpegAddon.linux.x64.node
