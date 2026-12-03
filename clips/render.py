import os
from pathlib import Path
from .media import RangeUnavailable, RemoteVideo, command, encode, ffmpeg

def output_size(fast_mode=True):
    # Keep analysis fast while allowing full-resolution rendering independently.
    import os
    requested = os.getenv("OUTPUT_RESOLUTION", "720").strip().lower()
    return (720, 1280) if requested in {"720", "720p", "hd"} else (1080, 1920)


def encoder_settings(fast_mode=True):
    import os
    width, _ = output_size(fast_mode)
    default_preset = "ultrafast" if width <= 720 else "veryfast"
    default_crf = "24" if width <= 720 else "22"
    preset = os.getenv("ENCODER_PRESET", default_preset).strip() or default_preset
    crf = os.getenv("VIDEO_CRF", default_crf).strip() or default_crf
    return preset, crf


def header_for(fast_mode=True):
    width, height = output_size(fast_mode)
    scale = width / 1080
    speech_size = round(76 * scale)
    hook_size = round(74 * scale)
    speech_outline = max(3, round(5 * scale))
    hook_outline = max(3, round(5 * scale))
    speech_shadow = max(1, round(2 * scale))
    hook_shadow = max(1, round(2 * scale))
    speech_margins = (round(65*scale), round(105*scale), round(340*scale))
    hook_margins = (round(80*scale), round(100*scale), round(200*scale))
    return f"""[Script Info]
ScriptType: v4.00+
PlayResX: {width}
PlayResY: {height}
WrapStyle: 0
ScaledBorderAndShadow: yes

[V4+ Styles]
Format: Name, Fontname, Fontsize, PrimaryColour, SecondaryColour, OutlineColour, BackColour, Bold, Italic, Underline, StrikeOut, ScaleX, ScaleY, Spacing, Angle, BorderStyle, Outline, Shadow, Alignment, MarginL, MarginR, MarginV, Encoding
Style: Speech,Arial,{speech_size},&H00FFFFFF,&H00FFFFFF,&H00202020,&H80000000,-1,0,0,0,100,100,0,0,1,{speech_outline},{speech_shadow},2,{speech_margins[0]},{speech_margins[1]},{speech_margins[2]},1
Style: Hook,Arial,{hook_size},&H00FFFFFF,&H00FFFFFF,&H00141414,&H90000000,-1,0,0,0,100,100,0,0,1,{hook_outline},{hook_shadow},8,{hook_margins[0]},{hook_margins[1]},{hook_margins[2]},1

[Events]
Format: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text
"""


def safe(text):
    return " ".join(text.translate(str.maketrans({"\\": "／", "{": "(", "}": ")"})).split())


def clock(seconds):
    cs = max(0, round(seconds * 100))
    return f"{cs//360000}:{cs//6000%60:02}:{cs//100%60:02}.{cs%100:02}"


def events(rows, moment, split_screen=False, main_position="center", fast_mode=True):
    start, end = moment["start"], moment["end"]
    header = header_for(fast_mode)
    if split_screen and main_position == "top":
        width, height = output_size(fast_mode)
        scale = width / 1080
        old = f",{round(65*scale)},{round(105*scale)},{round(340*scale)},1"
        header = header.replace(old, f",{round(65*scale)},{round(105*scale)},{round(1000*scale)},1")
    lines = [header]

    def add(a, b, style, text):
        if clock(a) != clock(b) and b > a:
            lines.append(f"Dialogue: 0,{clock(a)},{clock(b)},{style},,0,0,0,,{text}\n")

    if moment.get("method") != "whole":
        add(0, min(4, end-start), "Hook", safe(moment["hook"]))
    for row in rows:
        words = [w for w in row["words"] if start <= (w["s"]+w["e"])/2 < end]
        groups = []
        while words:
            size = 2 if len(words) == 4 else 3
            groups.append(words[:size])
            words = words[size:]
        for group in groups:
            for i, word in enumerate(group):
                label = " ".join(r"{\c&H64F3FF&}" + safe(w["t"]) + r"{\rSpeech}" if k == i
                                 else safe(w["t"]) for k, w in enumerate(group))
                stop = min(group[i+1]["s"], word["e"] + 0.18) if i+1 < len(group) else word["e"]
                add(max(0, word["s"]-start), min(end, stop)-start, "Speech", label)
    return "".join(lines)


def banner_schedule(duration, count=0, times=None):
    if times is not None:
        values = sorted(float(value) for value in times)
    elif count > 0:
        values = [duration * i / (count + 1) for i in range(1, count + 1)]
    else:
        values = []
    result = []
    for value in values:
        if 0.5 <= value < duration - 0.5 and (not result or value - result[-1] >= 0.5):
            result.append(round(value, 3))
    return result


def ffmpeg_threads():
    """FFMPEG_THREADS: число или auto/0 (по числу ядер, максимум 4)."""
    try:
        n = int(os.getenv("FFMPEG_THREADS", "auto"))
    except ValueError:
        n = 0
    return str(max(1, min(4, n if n > 0 else (os.cpu_count() or 2))))


def filter_threads():
    try:
        n = int(os.getenv("FFMPEG_FILTER_THREADS", "auto"))
    except ValueError:
        n = 0
    return str(max(1, min(2, n if n > 0 else (os.cpu_count() or 1))))


def rate_args(seconds):
    """Ограничивает битрейт так, чтобы клип сразу влезал в лимит Telegram (50 МБ).
    Тогда боту не приходится кодировать готовый файл второй раз перед отправкой."""
    if os.getenv("BOT_API_LOCAL_MODE", "0").strip() == "1":
        return []
    try:
        target_mb = float(os.getenv("TELEGRAM_TARGET_MB", "46"))
    except ValueError:
        target_mb = 46.0
    video = max(350_000, min(6_000_000, int(target_mb * 1048576 * 8 / max(seconds, 1)) - 128_000))
    return ["-maxrate", str(video), "-bufsize", str(video * 2)]


def gameplay_panel(gameplay, width, height):
    """Один раз готовит нижнюю/верхнюю половину кадра с геймплеем (720x640, 30 fps, H.264).
    Исходный геймплей часто 1080x1920 HEVC 60 fps, и декодировать его заново для каждого клипа очень долго.
    Возвращает путь к готовой панели или None (тогда работает старая схема)."""
    import hashlib
    import tempfile
    try:
        gameplay = Path(gameplay)
        half = height // 2
        blur_w, fg_w = max(1, width // 4), width // 2
        stat = gameplay.stat()
        key = hashlib.sha1(f"{gameplay.resolve()}|{stat.st_size}|{int(stat.st_mtime)}|{width}x{height}|v1"
                           .encode()).hexdigest()[:16]
        cache = Path(os.getenv("PANEL_CACHE_DIR") or (Path(tempfile.gettempdir()) / "stream-clips-panels"))
        cache.mkdir(parents=True, exist_ok=True)
        target = cache / f"panel-{key}.mp4"
        if target.is_file() and target.stat().st_size > 0:
            return target
        length = float(command(["ffprobe", "-v", "error", "-show_entries", "format=duration",
                                "-of", "default=nw=1:nk=1", gameplay]).strip())
        if length > 120:
            return None
        graph = (f"[0:v:0]fps=30,split=2[gbg0][gfg0];"
                 f"[gbg0]scale={blur_w}:{max(1,height//4)}:force_original_aspect_ratio=increase:flags=lanczos,"
                 f"crop={blur_w}:{max(1,height//4)},boxblur=12:2,scale={width}:{half},setsar=1[gamebg];"
                 f"[gfg0]scale={fg_w}:{half}:force_original_aspect_ratio=decrease:flags=lanczos:"
                 f"force_divisible_by=2,setsar=1[gamefg];"
                 "[gamebg][gamefg]overlay=(W-w)/2:(H-h)/2,format=yuv420p[out]")
        tmp = target.with_name(target.stem + ".tmp.mp4")
        ffmpeg("-i", gameplay, "-filter_complex", graph, "-map", "[out]", "-an", "-r", "30",
               "-c:v", "libx264", "-preset", "veryfast", "-crf", "18", "-g", "30",
               "-pix_fmt", "yuv420p", "-movflags", "+faststart", tmp)
        tmp.replace(target)
        return target
    except Exception:
        return None


def _main_graph(game_index=None, gameplay_position="bottom", fast_mode=True, panel=False):
    width, height = output_size(fast_mode)
    half = height // 2
    blur_w, blur_h = max(1, width // 4), max(1, half // 4)
    fg_w = width // 2
    if game_index is None:
        if os.getenv("FILL_MODE", "fit").strip().lower() == "cover":
            # Режим cover (FILL_MODE=cover): на весь экран 9:16, масштабируем с запасом и обрезаем лишнее по бокам.
            # CROP_X: 0 = левый край кадра, 0.5 = центр, 1 = правый край.
            try:
                crop_x = min(1.0, max(0.0, float(os.getenv("CROP_X", "0.5"))))
            except ValueError:
                crop_x = 0.5
            return (f"[0:v:0]fps=30,scale=trunc(iw*sar/2)*2:ih,setsar=1,"
                    f"scale={width}:{height}:force_original_aspect_ratio=increase:flags=lanczos,"
                    f"crop={width}:{height}:(iw-{width})*{crop_x}:(ih-{height})/2,"
                    "setsar=1,ass=text.ass,format=yuv420p[out]")
        return (f"[0:v:0]fps=30,scale=trunc(iw*sar/2)*2:ih,setsar=1,split=2[bg][fg];"
                f"[bg]scale={blur_w}:{max(1,height//4)}:force_original_aspect_ratio=increase:flags=lanczos,crop={blur_w}:{max(1,height//4)},"
                f"boxblur=12:2,scale={width}:{height},setsar=1[back];"
                f"[fg]scale={width}:{height}:force_original_aspect_ratio=decrease:flags=lanczos:"
                f"force_divisible_by=2,setsar=1[front];"
                "[back][front]overlay=(W-w)/2:(H-h)/2,ass=text.ass,format=yuv420p[out]")

    graph = (f"[0:v:0]fps=30,scale=trunc(iw*sar/2)*2:ih,setsar=1,split=2[mbg][mfg];"
             f"[mbg]scale={blur_w}:{max(1,half//4)}:force_original_aspect_ratio=increase:flags=lanczos,crop={blur_w}:{max(1,half//4)},"
             f"boxblur=12:2,scale={width}:{half},setsar=1[mainbg];"
             f"[mfg]scale={width}:{half}:force_original_aspect_ratio=decrease:flags=lanczos:"
             f"force_divisible_by=2,setsar=1[mainfg];"
             "[mainbg][mainfg]overlay=(W-w)/2:(H-h)/2[main];")
    if panel:
        # Готовая панель геймплея уже нужного размера: только выравниваем fps.
        graph += f"[{game_index}:v:0]fps=30,setsar=1[game];"
    else:
        graph += (f"[{game_index}:v:0]fps=30,split=2[gbg0][gfg0];"
                  f"[gbg0]scale={blur_w}:{max(1,height//4)}:force_original_aspect_ratio=increase:flags=lanczos,crop={blur_w}:{max(1,height//4)},"
                  f"boxblur=12:2,scale={width}:{half},setsar=1[gamebg];"
                  f"[gfg0]scale={fg_w}:{half}:force_original_aspect_ratio=decrease:flags=lanczos:"
                  f"force_divisible_by=2,setsar=1[gamefg];"
                  "[gamebg][gamefg]overlay=(W-w)/2:(H-h)/2[game];")
    stack = "[game][main]vstack=inputs=2" if gameplay_position == "top" else "[main][game]vstack=inputs=2"
    return graph + stack + ",ass=text.ass,format=yuv420p[out]"


def _has_audio_track(path):
    try:
        return bool(command([
            "ffprobe", "-v", "error", "-select_streams", "a:0",
            "-show_entries", "stream=index", "-of", "csv=p=0", path
        ]).strip())
    except Exception:
        return False


def _banner_graph(graph, audio_map, inputs, banner, times, duration, pause, width, height):
    """Достраивает граф так, чтобы реклама вставлялась в тот же проход кодирования.
    Раньше клип кодировался целиком, а потом ещё раз целиком ради вставок рекламы."""
    banner = Path(banner)
    is_video = banner.suffix.lower() in {".mp4", ".mov", ".mkv", ".webm", ".m4v", ".avi"}
    has_audio = is_video and _has_audio_track(banner)
    first_ad = sum(1 for item in inputs if str(item) == "-i")
    extra, parts = [], []
    count = len(times) + 1
    cut = [0.0, *times, duration]

    split_v = "".join(f"[mv{k}]" for k in range(count)) + "".join(f"[mf{k}]" for k in range(len(times)))
    split_a = "".join(f"[ma{k}]" for k in range(count))
    chain = [graph,
             f"[out]split={count + len(times)}{split_v}",
             f"[{audio_map}]aresample=48000,aformat=sample_fmts=fltp:channel_layouts=stereo,asplit={count}{split_a}"]
    vparts, aparts = [], []
    for k in range(count):
        chain.append(f"[mv{k}]trim=start={cut[k]:.6f}:end={cut[k+1]:.6f},setpts=PTS-STARTPTS[sv{k}]")
        chain.append(f"[ma{k}]atrim=start={cut[k]:.6f}:end={cut[k+1]:.6f},asetpts=PTS-STARTPTS[sa{k}]")
        vparts.append(f"[sv{k}]")
        aparts.append(f"[sa{k}]")
        if k < len(times):
            idx = first_ad + k
            if is_video:
                extra += ["-stream_loop", "-1", "-t", f"{pause:.6f}", "-i", banner]
            else:
                extra += ["-loop", "1", "-framerate", "30", "-t", f"{pause:.6f}", "-i", banner]
            # Основной ролик замирает на стоп-кадре, баннер лежит по центру целиком:
            # без обрезки, без растяжения, без размытия.
            chain.append(
                f"[mf{k}]trim=start={times[k]:.6f}:end={times[k]+0.2:.6f},setpts=PTS-STARTPTS,"
                f"trim=end_frame=1,loop=loop=-1:size=1:start=0,setpts=N/(30*TB),"
                f"trim=duration={pause:.6f},setpts=PTS-STARTPTS[fz{k}]")
            chain.append(
                f"[{idx}:v:0]trim=duration={pause:.6f},setpts=PTS-STARTPTS,fps=30,"
                f"scale=trunc(iw*sar/2)*2:ih,setsar=1,"
                f"scale={width}:{height}:force_original_aspect_ratio=decrease:flags=lanczos:"
                f"force_divisible_by=2,setsar=1,format=yuva420p[adf{k}]")
            chain.append(f"[fz{k}][adf{k}]overlay=(W-w)/2:(H-h)/2:shortest=1,format=yuv420p[ad{k}]")
            if has_audio:
                chain.append(
                    f"[{idx}:a:0]atrim=duration={pause:.6f},asetpts=PTS-STARTPTS,"
                    f"aresample=48000,aformat=sample_fmts=fltp:channel_layouts=stereo,"
                    f"volume=2.2,alimiter=limit=0.95[adsnd{k}]")
            else:
                chain.append(f"anullsrc=r=48000:cl=stereo,atrim=duration={pause:.6f},"
                             f"asetpts=PTS-STARTPTS[adsnd{k}]")
            vparts.append(f"[ad{k}]")
            aparts.append(f"[adsnd{k}]")
    chain.append("".join(vparts) + f"concat=n={len(vparts)}:v=1:a=0,format=yuv420p[outv]")
    chain.append("".join(aparts) + f"concat=n={len(aparts)}:v=0:a=1[outa]")
    return ";".join(chain), extra


def _clean_times(times, duration):
    result = []
    for value in sorted(float(item) for item in times):
        if 0.5 <= value < duration - 0.5 and (not result or value - result[-1] >= 0.5):
            result.append(value)
    return result


def render(video, rows, moment, path, scratch, on_position, gameplay=None,
           gameplay_position="bottom", banner=None, banner_times=None, banner_seconds=5):
    fast_mode = os.getenv("FAST_MODE", "1").strip().lower() not in ("0", "false", "no", "off")
    width, height = output_size(fast_mode)
    preset, crf = encoder_settings(fast_mode)
    threads, fthreads = ffmpeg_threads(), filter_threads()
    ass = scratch / "text.ass"
    split_screen = gameplay is not None
    main_position = "top" if gameplay_position == "bottom" else "bottom"
    ass.write_text(events(rows, moment, split_screen=split_screen, main_position=main_position,
                          fast_mode=fast_mode), encoding="utf-8-sig")
    duration = moment["end"] - moment["start"]

    if isinstance(video, RemoteVideo):
        inputs, audio_map = video.inputs(moment["start"])
    else:
        inputs, audio_map = ["-ss", str(moment["start"]), "-i", video], "0:a:0"

    panel = None
    game_index = None
    if gameplay is not None:
        panel = gameplay_panel(gameplay, width, height)
        game_index = 1 if audio_map == "0:a:0" else 2
        inputs += ["-stream_loop", "-1", "-i", panel or gameplay]

    graph = _main_graph(game_index, gameplay_position, fast_mode, panel=panel is not None)
    times = _clean_times(banner_times or [], duration) if banner else []
    pause = max(1 / 30, float(banner_seconds))
    output_seconds = duration + len(times) * pause

    if times:
        graph, extra = _banner_graph(graph, audio_map, inputs, banner, times, duration, pause, width, height)
        inputs += extra
        maps = ["-map", "[outv]", "-map", "[outa]", "-t", str(output_seconds)]
    else:
        maps = ["-map", "[out]", "-map", audio_map, "-t", str(duration)]

    encode([*inputs, "-filter_complex_threads", fthreads, "-filter_complex", graph, *maps,
            "-c:v", "libx264", "-preset", preset, "-crf", crf, *rate_args(output_seconds),
            "-threads", threads, "-c:a", "aac", "-b:a", "128k",
            "-movflags", "+faststart", path], scratch, on_position,
           remote=isinstance(video, RemoteVideo))

    seek = min(1, duration / 3)
    ffmpeg("-ss", str(seek), "-i", path, "-frames:v", "1", "-vf", "scale=270:480",
           "-q:v", "3", path.with_suffix(".jpg"))
