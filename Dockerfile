FROM python:3.11-slim-bookworm

ENV PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1 \
    PIP_NO_CACHE_DIR=1 \
    BOT_WORK_DIR=/tmp/stream-clips \
    BOT_LOG_DIR=/tmp/stream-clips/logs \
    HF_HOME=/app/data/huggingface \
    FAST_MODE=1 \
    OUTPUT_RESOLUTION=1080 \
    ENCODER_PRESET=veryfast \
    VIDEO_CRF=22 \
    WHISPER_MODEL=tiny \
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

# Deno is used by yt-dlp's JavaScript challenge solver for supported YouTube formats.
RUN curl -fsSL https://deno.land/install.sh | DENO_INSTALL=/usr/local sh

COPY requirements.txt ./
RUN pip install --no-cache-dir -r requirements.txt

COPY bot.py run.py ./
COPY clips ./clips
COPY assets ./assets

RUN mkdir -p /app/data/huggingface /tmp/stream-clips/logs \
    && chmod -R 777 /app/data /tmp/stream-clips

CMD ["python", "bot.py"]
