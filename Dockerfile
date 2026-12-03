FROM python:3.11-slim-bookworm
COPY --from=denoland/deno:bin /deno /usr/local/bin/deno

ENV PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1 \
    PIP_NO_CACHE_DIR=1 \
    BOT_WORK_DIR=/tmp/stream-clips \
    BOT_LOG_DIR=/tmp/stream-clips/logs \
    HF_HOME=/app/data/huggingface \
    FAST_MODE=1 \
    OUTPUT_RESOLUTION=720 \
    ENCODER_PRESET=ultrafast \
    VIDEO_CRF=24 \
    WHISPER_MODEL=base \
    SUBTITLE_LANG=ru \
    WHISPER_CPU_THREADS=2 \
    PANEL_CACHE_DIR=/app/data/panels \
    SOURCE_MAX_HEIGHT=720 \
    RESULT_RETENTION_HOURS=6 \
    BOT_API_LOCAL_MODE=0

WORKDIR /app

RUN apt-get update && apt-get install -y --no-install-recommends \
      ffmpeg \
      libgomp1 \
      fonts-liberation \
      ca-certificates \
      curl \
    && rm -rf /var/lib/apt/lists/*

# Verify the JavaScript runtime required by yt-dlp YouTube extraction.
RUN deno --version

COPY requirements.txt ./
RUN pip install --no-cache-dir -r requirements.txt

COPY bot.py run.py ./
COPY clips ./clips
COPY assets ./assets

# Готовим панель геймплея заранее, чтобы первый клип не тратил на это время.
RUN python -c "from clips.render import gameplay_panel; print(gameplay_panel('assets/gameplay/ball-escape.mp4', 720, 1280))" || true

RUN mkdir -p /app/data/huggingface /tmp/stream-clips/logs \
    && chmod -R 777 /app/data /tmp/stream-clips

CMD ["python", "bot.py"]
