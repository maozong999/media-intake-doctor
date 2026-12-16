FROM python:3.12-alpine

ARG VERSION=dev

LABEL org.opencontainers.image.title="media-intake-doctor" \
      org.opencontainers.image.version="${VERSION}" \
      org.opencontainers.image.description="媒体入库体检：MoviePilot → 本地 strm → Emby 三层核对" \
      org.opencontainers.image.licenses="MIT" \
      org.opencontainers.image.source="https://github.com/maozong999/media-intake-doctor"

ENV PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1 \
    PYTHONPATH=/app \
    TZ=Asia/Shanghai

# 运行期零第三方依赖，也不需要 tzdata：时间统一由 app/clock.py 按 UTC+8 计算
RUN addgroup -g 10001 -S app \
 && adduser -u 10001 -S -G app -h /app app \
 && mkdir -p /app /config/state /config/reports /config/logs /media \
 && chown -R app:app /app /config

WORKDIR /app
COPY --chown=app:app app ./app

USER app

VOLUME ["/config"]

# 网页控制台端口（默认关闭；需 web.enabled=true 且设置口令才会监听）
EXPOSE 8080

# 健康检查看的是「最近一次运行是否成功且未过期」，不是进程是否活着：
# 调度卡死、连续失败都会让容器变 unhealthy，便于外部监控发现。
HEALTHCHECK --interval=5m --timeout=20s --start-period=2m --retries=3 \
  CMD python -m app.main --health || exit 1

STOPSIGNAL SIGTERM

ENTRYPOINT ["python", "-m", "app.main"]
CMD ["--daemon"]