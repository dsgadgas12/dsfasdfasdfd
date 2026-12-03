# Stream Clips Bot — Bothost deployment

This archive is prepared for Bothost's Linux/Docker deployment. The entry point is `bot.py`.

## Deploy

1. In Bothost, enable **Profile → Interface → Upload bot from archive** if the button is hidden.
2. Open **My Bots → Upload from archive** and upload this ZIP.
3. Select Telegram / Python (`python-telegram-bot`) if asked.
4. Set the main file to `bot.py` (also declared in `bothost.json`).
5. Enable **Use custom Dockerfile**. The included Dockerfile installs FFmpeg, ffprobe, fonts and Deno, then installs Python dependencies.
6. Enter the token from BotFather in the token field / `BOT_TOKEN` environment variable.
7. Use **Long polling**. Do not enable webhook, web server, domain or port for this build.
8. Deploy and check the build log, then the runtime log. Send `/start` to the Telegram bot.

Archive upload is documented by Bothost as available on Basic and Pro plans. If you deploy from Git instead, put the contents of this archive in the repository root and enable the custom Dockerfile there.

## Environment variables

The Dockerfile provides these defaults. Set or override them in Bothost's environment-variable panel:

- `BOT_TOKEN` — required; Bothost may also provide `TELEGRAM_BOT_TOKEN` or `API_TOKEN`.
- `FAST_MODE=1` — skips the second Whisper timing pass to speed up highlight rendering; it does not lower output resolution.
- `OUTPUT_RESOLUTION=720` — Basic profile renders 720×1280 vertical MP4 to reduce CPU and RAM load.
- `ENCODER_PRESET=ultrafast` and `VIDEO_CRF=24` — prioritise speed and manageable file size on Basic.
- `WHISPER_MODEL=tiny` and `WHISPER_CPU_THREADS=2` — low-memory speech recognition for highlights. Whole-video and split modes skip Whisper.
- `SOURCE_MAX_HEIGHT=720` — download YouTube video at up to 720p instead of pulling 1080p only to downscale it.
- `FFMPEG_THREADS=2` and `FFMPEG_FILTER_THREADS=1` — keep encoding within the Basic CPU budget.
- `RESULT_RETENTION_HOURS=6` — failed/unconfirmed outputs are removed after this period.
- `BOT_API_LOCAL_MODE=0` — use Telegram's regular cloud Bot API.
- `BOT_WORK_DIR=/tmp/stream-clips` — temporary input/output files; this is intentionally ephemeral.
- `BOT_LOG_DIR=/tmp/stream-clips/logs` — bounded rotating logs.
- `HF_HOME=/app/data/huggingface` — persistent cache for Whisper weights.

Do not add a `.env` file with a real token to the archive. Use Bothost's environment-variable panel.

## Storage behaviour

- Input videos, uploaded gameplay/ad clips, temporary render files and finished MP4s are stored under `/tmp/stream-clips`.
- Ad videos are shown whole (no crop, no stretch, no blur): centered over a freeze-frame of the clip, scaled to fit the 9:16 frame width.
- Basic profile output is 720×1280 and uses Lanczos scaling with H.264 CRF 24. The ad still fills the complete vertical frame with cover-cropping and no black bars.
- After Telegram confirms a clip upload, the bot deletes its local MP4 copy.
- When all clips are delivered, the result folder is removed.
- Failed/oversized files are retained temporarily and stale jobs are cleaned up after the configured retention period.
- Only the downloaded Whisper model cache is stored persistently in `/app/data/huggingface`, so it does not need to be downloaded after every restart.
- This bot does not use an application database.

## Resource and Telegram limits

Video processing is CPU/RAM intensive. Basic is a constrained CPU/RAM environment. This build limits itself to one job at a time, two Whisper CPU threads, two FFmpeg encoder threads, one filter thread and 720p source/output to reduce memory pressure. Long recordings can still take a while because CPU-only video encoding is inherently demanding.

With Telegram's standard cloud Bot API, bots can download files up to 20 MB and send videos up to 50 MB. For larger input videos, send a supported YouTube link. Outputs over the cloud send limit are re-encoded for Telegram where possible. `BOT_API_LOCAL_MODE` must remain `0` unless a separate Local Bot API server is configured.

The process uses long polling and does not need a public web port. Keep only one running instance with this bot token; a second instance can cause Telegram `Conflict` errors.


## YouTube JavaScript runtime (Deno)

The Bothost image installs Deno from the official `denoland/deno:bin` image and checks it during Docker build. `requirements.txt` also uses `yt-dlp[default,deno]` so platforms that build from Python requirements install the runtime and yt-dlp-ejs components. The Python yt-dlp options explicitly enable Deno. If YouTube still prints the missing-runtime warning after redeployment, inspect the build log and confirm `deno --version` succeeds in the runtime container.

## Speed / fullscreen notes

- `FILL_MODE=fit` (default): the whole video is visible in the middle over a blurred background, subtitles below. `FILL_MODE=cover` fills the 9:16 frame by cropping; `CROP_X` (0–1) picks which part of a 16:9 frame is kept.
- Gameplay is pre-rendered once into a 720x640 H.264 panel (cached in `PANEL_CACHE_DIR`), instead of decoding the 1080x1920 HEVC 60 fps file for every clip.
- Ads are inserted in the same encoding pass (previously each clip was encoded twice).
- Bitrate is capped so each clip fits Telegram's 50 MB limit right away (`TELEGRAM_TARGET_MB`, default 46), so the bot rarely has to re-encode before sending. Ignored when `BOT_API_LOCAL_MODE=1`.
- `FFMPEG_THREADS` / `FFMPEG_FILTER_THREADS` default to `auto` (number of CPU cores, up to 4 / 2).
- `SUBTITLE_LANG=ru` (default): subtitles are Russian only (Whisper is forced to Russian; only Russian YouTube caption tracks are used). Set `auto` for the old behaviour. `WHISPER_MODEL=base` is used by default because `tiny` is poor at Russian; set `tiny` back for speed.
