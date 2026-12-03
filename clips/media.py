import json
import os
import re
import shutil
import subprocess
import time
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

MAX_SECONDS = 3 * 3600
MAX_BYTES = 8 * 1024**3


class Problem(Exception):
    """Сообщение, которое можно показать пользователю."""


class RangeUnavailable(Problem):
    """Источник требует перехода к полной загрузке."""


def save(path, value):
    path.write_text(json.dumps(value, ensure_ascii=False, indent=2), encoding="utf-8")


def command(args, cwd=None):
    result = subprocess.run([str(x) for x in args], cwd=cwd, capture_output=True,
                            encoding="utf-8", errors="replace")
    if result.returncode:
        tail = result.stderr.strip().splitlines()[-6:]
        raise Problem("Ошибка обработки медиафайла. " + "\n".join(tail))
    return result.stdout


def ffmpeg(*args, cwd=None):
    return command(["ffmpeg", "-hide_banner", "-loglevel", "error", "-nostdin", "-y", *args], cwd)


def check_tools():
    for name in ("ffmpeg", "ffprobe"):
        if not shutil.which(name):
            raise Problem(f"Не найден {name}. Установите FFmpeg и откройте новое окно терминала.")


def check_duration(seconds):
    if not seconds or seconds < 15:
        raise Problem("Нужна законченная запись длительностью от 15 секунд.")
    if seconds > MAX_SECONDS:
        raise Problem("Запись длиннее трёх часов. Выберите более короткое видео.")


def probe(path):
    if path.stat().st_size > MAX_BYTES:
        raise Problem("Исходный файл больше 8 ГиБ.")
    report = json.loads(command(["ffprobe", "-v", "error", "-show_format", "-show_streams",
                                 "-of", "json", path]))
    streams = report["streams"]
    if not any(s.get("codec_type") == "video" and not s.get("disposition", {}).get("attached_pic")
               for s in streams):
        raise Problem("В файле нет видеодорожки.")
    if not any(s.get("codec_type") == "audio" for s in streams):
        raise Problem("В файле нет звуковой дорожки. Нужна запись с речью.")
    try:
        duration = float(report["format"]["duration"])
    except (KeyError, ValueError):
        raise Problem("Не удалось определить длительность видео.")
    check_duration(duration)
    return duration


def youtube_url(value):
    if value.startswith(("youtube.com/", "www.youtube.com/", "m.youtube.com/", "youtu.be/")):
        value = "https://" + value
    u = urlsplit(value)
    host = (u.hostname or "").lower()
    if u.scheme not in ("http", "https") or u.username or u.password:
        raise Problem("Вставьте ссылку YouTube на видео, Shorts или запись стрима.")
    if host == "youtu.be":
        video_id = u.path.strip("/")
    elif host in ("www.youtube.com", "m.youtube.com", "youtube.com"):
        if u.path == "/watch":
            video_id = parse_qs(u.query).get("v", [""])[0]
        else:
            m = re.fullmatch(r"/(?:shorts|live|embed)/([\w-]+)/?", u.path)
            video_id = m[1] if m else ""
    else:
        raise Problem("Поддерживаются ссылки YouTube. Для другой площадки укажите локальный файл.")
    if not re.fullmatch(r"[a-zA-Z0-9_-]{11}", video_id):
        raise Problem("Нужна ссылка на конкретное видео. Откройте его и нажмите «Поделиться».")
    return "https://www.youtube.com/watch?v=" + video_id


def download_error(error):
    msg = str(error).lower()
    if "private" in msg or "members-only" in msg:
        return "Видео закрыто владельцем. Выберите доступную запись или свой локальный файл."
    if "age" in msg and ("restrict" in msg or "confirm" in msg):
        return "У видео возрастное ограничение. Выберите другую запись или свой файл."
    if "unavailable" in msg or "removed" in msg:
        return "Видео удалено или недоступно для просмотра."
    if any(s in msg for s in ("bot", "403", "429", "sign in")):
        return "YouTube отклонил скачивание. Обновите yt-dlp или укажите файл с компьютера."
    return "Скачивание не удалось. Проверьте интернет, обновите yt-dlp или укажите локальный файл."


def get_captions(ydl, info, scratch, log):
    # Переводные автоматические дорожки не принимаем за исходную речь.
    for field in ("subtitles", "automatic_captions"):
        tracks = info.get(field) or {}
        for lang in sorted(tracks, key=lambda key: (not key.endswith("-orig"), key)):
            wanted = os.getenv("SUBTITLE_LANG", "ru").strip().lower()
            if (wanted in ("", "auto") and lang.split("-")[0] not in ("ru", "en")) or \
                    (wanted not in ("", "auto") and lang.split("-")[0] != wanted):
                continue
            formats = tracks[lang]
            for ext in ("json3", "vtt"):
                track = next((x for x in formats if x.get("ext") == ext and x.get("url")
                              and "tlang" not in parse_qs(urlsplit(x["url"]).query)), None)
                if track is None:
                    continue
                try:
                    with ydl.urlopen(track["url"]) as response:
                        data = response.read(24 * 1024**2 + 1)
                    if data and len(data) <= 24 * 1024**2:
                        path = scratch / ("captions." + ext)
                        path.write_bytes(data)
                        return path
                except Exception:
                    log("Не удалось получить дорожку субтитров. Проверяю другие варианты.")
    return None


class RemoteVideo:
    """Extract once, reuse the selected formats and HTTP headers for each time window."""

    def __init__(self, info, options, scratch, job, meta, log):
        self.info = info
        self.options = options
        self.scratch = scratch
        self.job = job
        self.meta = meta
        self.log = log
        self.formats = info.get("requested_formats") or [info]
        self.video = next((f for f in self.formats if f.get("vcodec") not in (None, "none")), None)
        self.audio = next((f for f in self.formats if f.get("acodec") not in (None, "none")), None)
        self.verified = set()
        self.local = None

    def _http_input(self, fmt, start):
        if not fmt or not fmt.get("url"):
            raise RangeUnavailable("У записи нет подходящей дорожки для выборочной загрузки.")
        protocol = fmt.get("protocol")
        if protocol not in ("https", "http", "m3u8_native", "m3u8"):
            raise RangeUnavailable("Формат этой записи требует обычного скачивания.")
        headers = {**self.info.get("http_headers", {}), **fmt.get("http_headers", {})}
        headers = {k: str(v) for k, v in headers.items() if k.lower() not in
                   ("host", "range", "accept-encoding", "connection") and
                   all(c not in str(k)+str(v) for c in "\r\n")}
        args = ["-rw_timeout", "15000000", "-probesize", "262144", "-analyzeduration", "1000000"]
        if protocol in ("https", "http"):
            # Без поддержки Range дальний seek может выкачать весь префикс записи.
            if fmt["url"] not in self.verified:
                import yt_dlp
                from yt_dlp.networking import Request
                try:
                    request = Request(fmt["url"], headers={**headers, "Range": "bytes=1-1"})
                    with yt_dlp.YoutubeDL(self.options) as ydl, ydl.urlopen(request) as response:
                        if response.status != 206 or not response.headers.get("Content-Range","").startswith("bytes 1-"):
                            raise RangeUnavailable("Источник не поддерживает чтение по диапазонам.")
                except Problem:
                    raise
                except Exception:
                    raise RangeUnavailable("Источник отклонил выборочное чтение.") from None
                self.verified.add(fmt["url"])
            args += ["-seekable", "1"]
        if headers:
            args += ["-headers", "".join(f"{k}: {v}\r\n" for k, v in headers.items())]
        return [*args, "-ss", str(start), "-i", fmt["url"]]

    def inputs(self, start):
        args = self._http_input(self.video, start)
        if self.audio == self.video:
            return args, "0:a:0"
        return args + self._http_input(self.audio, start), "1:a:0"

    def audio_piece(self, start, end, path):
        args = self._http_input(self.audio, start)
        try:
            ffmpeg(*args, "-t", str(end-start), "-map", "0:a:0", "-vn", "-ac", "1", "-ar", "16000", path)
        except Problem:
            raise Problem("Не удалось получить звук выбранного момента.") from None

    def _download(self, label, data, stem):
        import yt_dlp
        opts = {**self.options, "outtmpl": str(self.scratch / (stem + ".%(ext)s"))}
        self.log(label)
        try:
            with yt_dlp.YoutubeDL(opts) as ydl:
                ydl.process_info(data)
        except yt_dlp.utils.DownloadError as exc:
            raise Problem(download_error(exc)) from None
        files = [p for p in self.scratch.glob(stem + ".*") if len(p.suffixes) == 1
                 and p.suffix not in (".part", ".ytdl", ".temp")]
        if len(files) != 1 or files[0].stat().st_size > MAX_BYTES:
            raise Problem("Нет целого файла в пределах лимита 8 ГиБ. Попробуйте локальный источник.")
        return files[0]

    def analysis_audio(self):
        tracks = [f for f in self.info.get("formats", []) if f.get("vcodec") == "none"
                  and f.get("acodec") not in (None, "none") and f.get("url") and not f.get("has_drm")
                  and f.get("protocol") in ("http", "https", "m3u8", "m3u8_native")]
        if not tracks:
            return None
        def preference(fmt):
            bitrate = fmt.get("abr") or fmt.get("tbr") or 96
            language = (self.audio or {}).get("language")
            return (fmt.get("language") == language, fmt.get("language_preference") or 0, -abs(bitrate - 64))
        fmt = max(tracks, key=preference)
        data = {k: v for k, v in self.info.items() if k not in
                ("requested_formats", "requested_downloads", "formats", "url", "fragments", "manifest_url")}
        data.update(fmt)
        return self._download("Субтитров нет. Скачиваю только звук для распознавания…", data, "speech")

    def full(self):
        if self.local:
            return self.local
        estimate = sum(f.get("filesize") or f.get("filesize_approx") or 0 for f in self.formats)
        if estimate > MAX_BYTES:
            raise Problem("Исходник превышает лимит 8 ГиБ.")
        if estimate and shutil.disk_usage(self.scratch).free < 2 * estimate + 256 * 1024**2:
            raise Problem("Недостаточно места для скачивания и объединения дорожек.")
        path = self._download("Скачиваю запись целиком…", dict(self.info), "source")
        self.meta["duration"] = probe(path)
        self.local = path.replace(self.job / path.name)
        self.meta["source_file"] = self.local.name
        self.meta["download_mode"] = "full"
        return self.local


def download_hook(scratch, reporter):
    sizes, starts = {}, {}
    def update(event):
        if event["status"] != "downloading":
            return
        name = event.get("filename", "")
        done = event.get("downloaded_bytes") or 0
        now = time.monotonic()
        if name not in starts or done < sizes.get(name, 0):
            starts[name] = (now, done)
        sizes[name] = done
        if sum(sizes.values()) > MAX_BYTES:
            raise Problem("Скачивание превышает лимит 8 ГиБ.")
        if shutil.disk_usage(scratch).free < 128 * 1024**2:
            raise Problem("На диске заканчивается место.")
        total = event.get("total_bytes") or event.get("total_bytes_estimate")
        elapsed = now - starts[name][0]
        gain = done - starts[name][1]
        eta = None
        if total and elapsed >= 15 and gain > 0:
            eta = max(0, total-done) * elapsed / gain
        label = "Получено %.1f МБ" % (done / 1e6)
        if total:
            label += f" из {total/1e6:.1f} МБ · {min(100, round(100*done/total))}%"
        reporter.update("download", label, done, total, eta, throttle=True)
    return update



def inspect_source(value):
    """Read source metadata without downloading the video; useful before a bot menu."""
    value = str(value)
    local = Path(value).expanduser()
    if not value.startswith(("https://", "http://")) and local.is_file():
        path = local.resolve()
        return {"title": path.stem, "duration": probe(path), "local_path": str(path)}
    if not any(value.startswith(p) for p in ("https://", "http://", "youtube.com/",
                                             "www.youtube.com/", "m.youtube.com/", "youtu.be/")):
        raise Problem("Файл не найден. Проверьте путь или вставьте ссылку на YouTube.")
    url = youtube_url(value)
    try:
        import yt_dlp
    except ImportError:
        raise Problem("Установите зависимости из requirements.txt, чтобы читать YouTube.")
    max_height = max(360, min(1080, int(os.getenv("SOURCE_MAX_HEIGHT", "720"))))
    options = {"format": f"bv*[height<={max_height}]+ba/b[height<={max_height}]", "noplaylist": True,
               "quiet": True, "noprogress": True, "socket_timeout": 20, "retries": 3,
               "js_runtimes": {"deno": {}}}
    try:
        with yt_dlp.YoutubeDL(options) as ydl:
            info = ydl.extract_info(url, download=False)
    except yt_dlp.utils.DownloadError as exc:
        raise Problem(download_error(exc)) from None
    if info.get("live_status") in ("is_live", "is_upcoming", "post_live"):
        raise Problem("Стрим ещё идёт или обрабатывается. Дождитесь публикации записи.")
    if (info.get("age_limit") or 0) >= 18:
        raise Problem("Видео с возрастным ограничением. Укажите другой источник.")
    if info.get("availability") in ("private", "premium_only", "subscriber_only", "needs_auth"):
        raise Problem("Эта запись требует доступа. Укажите доступную запись или свой файл.")
    check_duration(info.get("duration"))
    return {"title": info.get("title") or "Видео", "duration": float(info["duration"]),
            "webpage_url": info.get("webpage_url") or url}

def source(value, scratch, job, log, reporter, parts=None):
    value = str(value)
    local = Path(value).expanduser()
    if not value.startswith(("https://", "http://")) and local.is_file():
        path = local.resolve()
        duration = probe(path)
        sidecar = next((path.with_suffix(ext) for ext in (".json3", ".vtt", ".srt")
                        if path.with_suffix(ext).is_file()), None)
        return path, sidecar, {"title": path.stem, "duration": duration, "local_path": str(path)}
    if not any(value.startswith(p) for p in ("https://", "http://", "youtube.com/",
                                             "www.youtube.com/", "m.youtube.com/", "youtu.be/")):
        raise Problem("Файл не найден. Проверьте путь или вставьте ссылку на YouTube.")
    url = youtube_url(value)
    try:
        import yt_dlp
    except ImportError:
        raise Problem("Установите зависимости из requirements.txt, чтобы скачивать с YouTube.")

    max_height = max(360, min(1080, int(os.getenv("SOURCE_MAX_HEIGHT", "720"))))
    options = {"format": f"bv*[height<={max_height}]+ba/b[height<={max_height}]", "noplaylist": True,
               "merge_output_format": "mkv", "quiet": True, "noprogress": True,
               "socket_timeout": 20, "retries": 2, "concurrent_fragment_downloads": 2,
               "js_runtimes": {"deno": {}}, "max_filesize": MAX_BYTES, "progress_hooks": [download_hook(scratch, reporter)]}
    try:
        with yt_dlp.YoutubeDL(options) as ydl:
            info = ydl.extract_info(url, download=False)
            if info.get("live_status") in ("is_live", "is_upcoming", "post_live"):
                raise Problem("Стрим ещё идёт или обрабатывается. Дождитесь публикации записи.")
            if (info.get("age_limit") or 0) >= 18:
                raise Problem("Видео с возрастным ограничением. Укажите другой источник.")
            if info.get("availability") in ("private", "premium_only", "subscriber_only", "needs_auth"):
                raise Problem("Эта запись требует доступа. Укажите доступную запись или свой файл.")
            check_duration(info.get("duration"))
            meta = {k: info.get(k) for k in ("id", "title", "channel", "channel_id", "uploader",
                                              "duration", "description", "chapters", "webpage_url")}
            captions = get_captions(ydl, info, scratch, log)
    except yt_dlp.utils.DownloadError as exc:
        raise Problem(download_error(exc)) from None
    remote = RemoteVideo(info, options, scratch, job, meta, log)
    # Рендерим выбранные диапазоны напрямую. Если источник не поддерживает Range,
    # render() сам один раз переключится на полную загрузку.
    meta["download_mode"] = "sections"
    return remote, captions, meta


def encode(args, cwd, on_position, remote=False):
    """Читает фактически закодированное время. stderr пишется в файл без риска блокировки pipe."""
    errors = cwd / "ffmpeg.log"
    argv = ["ffmpeg", "-hide_banner", "-loglevel", "error", "-nostdin", "-y",
            "-progress", "pipe:1", "-nostats", *map(str, args)]
    with errors.open("wb") as err:
        proc = subprocess.Popen(argv, cwd=cwd, stdout=subprocess.PIPE, stderr=err,
                                text=True, encoding="utf-8", errors="replace")
        try:
            for line in proc.stdout:
                key, _, raw = line.strip().partition("=")
                if key == "out_time_us" and raw.lstrip("-").isdigit():
                    on_position(max(0, int(raw) / 1_000_000))
            code = proc.wait()
        finally:
            proc.stdout.close()
            if proc.poll() is None:
                proc.kill()
                proc.wait()
    if code:
        detail = errors.read_text(encoding="utf-8", errors="replace")[-1500:]
        if remote:
            network_errors = ("http error", "server returned", "timed out", "error opening input",
                              "error during demuxing", "partial file", "stream ends prematurely",
                              "input/output error", "connection reset", "invalid data found")
            if any(text in detail.lower() for text in network_errors):
                raise RangeUnavailable("Ошибка при чтении удалённого фрагмента.") from None
            detail = re.sub(r"https?://\S+", "[видеодорожка]", detail)
        raise Problem("Не удалось собрать MP4. Проверьте место на диске и сборку FFmpeg. " + detail)
