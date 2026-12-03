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


def _main_graph(game_index=None, gameplay_position="bottom", fast_mode=True):
    width, height = output_size(fast_mode)
    half = height // 2
    blur_w, blur_h = max(1, width // 4), max(1, half // 4)
    fg_w = width // 2
    if game_index is None:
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
             "[mainbg][mainfg]overlay=(W-w)/2:(H-h)/2[main];"
             f"[{game_index}:v:0]fps=30,split=2[gbg0][gfg0];"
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


def insert_banner_pauses(source_path, banner_path, target_path, duration, times,
                         banner_seconds, scratch, on_position):
    if not times:
        source_path.replace(target_path)
        return

    pause = max(1 / 30, float(banner_seconds))
    import os
    fast_mode = os.getenv("FAST_MODE", "1").strip().lower() not in ("0", "false", "no", "off")
    width, height = output_size(fast_mode)
    ffmpeg_threads = str(max(1, min(4, int(os.getenv("FFMPEG_THREADS", "2")))))
    filter_threads = str(max(1, min(2, int(os.getenv("FFMPEG_FILTER_THREADS", "1")))))
    clean_times = []
    for value in sorted(float(item) for item in times):
        if 0.5 <= value < duration - 0.5 and (not clean_times or value - clean_times[-1] >= 0.5):
            clean_times.append(value)
    if not clean_times:
        source_path.replace(target_path)
        return

    banner_path = Path(banner_path)
    video_exts = {".mp4", ".mov", ".mkv", ".webm", ".m4v", ".avi"}
    banner_is_video = banner_path.suffix.lower() in video_exts
    banner_has_audio = banner_is_video and _has_audio_track(banner_path)

    inputs = ["-i", source_path]
    graph = []
    video_parts = []
    audio_parts = []
    cursor = 0.0
    input_index = 1

    for index, moment in enumerate(clean_times):
        if moment > cursor + 0.001:
            graph.append(f"[0:v]trim=start={cursor:.6f}:end={moment:.6f},setpts=PTS-STARTPTS[vpre{index}]")
            graph.append(f"[0:a]atrim=start={cursor:.6f}:end={moment:.6f},asetpts=PTS-STARTPTS,"
                         f"aresample=48000,aformat=sample_fmts=fltp:channel_layouts=stereo[apre{index}]")
            video_parts.append(f"[vpre{index}]")
            audio_parts.append(f"[apre{index}]")

        freeze_path = scratch / f"banner-freeze-{index:02d}.png"
        ffmpeg("-ss", str(moment), "-i", source_path, "-frames:v", "1", "-vf", f"scale={width}:{height}",
               "-q:v", "2", freeze_path)
        freeze_index = input_index
        inputs += ["-loop", "1", "-framerate", "30", "-t", str(pause), "-i", freeze_path]
        input_index += 1
        banner_index = input_index
        if banner_is_video:
            # Loop short ad clips as needed; trim to the selected pause duration.
            inputs += ["-stream_loop", "-1", "-i", banner_path]
        else:
            # Backwards compatibility for existing still-image banner files.
            inputs += ["-loop", "1", "-framerate", "30", "-t", str(pause), "-i", banner_path]
        input_index += 1

        graph.append(f"[{freeze_index}:v]scale={width}:{height},fps=30,setsar=1[vfreeze{index}]")
        if banner_is_video:
            # Full-screen cover: no letterbox, no inset frame, no blurred bars.
            # Keep aspect ratio and crop only the excess sides/top-bottom to fill 9:16.
            graph.append(
                f"[{banner_index}:v:0]trim=duration={pause:.6f},setpts=PTS-STARTPTS,fps=30,"
                f"scale={width}:{height}:force_original_aspect_ratio=increase:flags=lanczos,"
                f"crop={width}:{height}:(iw-{width})/2:(ih-{height})/2,setsar=1,format=yuv420p[advideo{index}]"
            )
            if banner_has_audio:
                graph.append(
                    f"[{banner_index}:a:0]atrim=duration={pause:.6f},asetpts=PTS-STARTPTS,"
                    f"aresample=48000,aformat=sample_fmts=fltp:channel_layouts=stereo,"
                    f"volume=2.2,alimiter=limit=0.95[ad_audio{index}]"
                )
                audio_parts.append(f"[ad_audio{index}]")
            else:
                graph.append(f"anullsrc=r=48000:cl=stereo,atrim=duration={pause:.6f},"
                             f"asetpts=PTS-STARTPTS[asilence{index}]")
                audio_parts.append(f"[asilence{index}]")
            ad_label = f"advideo{index}"
        else:
            # Still-image fallback follows the same full-screen cover layout.
            graph.append(
                f"[{banner_index}:v]scale={width}:{height}:force_original_aspect_ratio=increase:flags=lanczos,"
                f"crop={width}:{height}:(iw-{width})/2:(ih-{height})/2,setsar=1,format=yuv420p[banner{index}]"
            )
            graph.append(f"anullsrc=r=48000:cl=stereo,atrim=duration={pause:.6f},"
                         f"asetpts=PTS-STARTPTS[asilence{index}]")
            audio_parts.append(f"[asilence{index}]")
            ad_label = f"banner{index}"

        graph.append(f"[vfreeze{index}][{ad_label}]overlay=(W-w)/2:(H-h)/2:"
                     f"shortest=1:format=auto[vad{index}]")
        video_parts.append(f"[vad{index}]")
        cursor = moment

    if cursor < duration - 0.001:
        graph.append(f"[0:v]trim=start={cursor:.6f}:end={duration:.6f},setpts=PTS-STARTPTS[vlast]")
        graph.append(f"[0:a]atrim=start={cursor:.6f}:end={duration:.6f},asetpts=PTS-STARTPTS,"
                     "aresample=48000,aformat=sample_fmts=fltp:channel_layouts=stereo[alast]")
        video_parts.append("[vlast]")
        audio_parts.append("[alast]")

    graph.append("".join(video_parts) + f"concat=n={len(video_parts)}:v=1:a=0,format=yuv420p[outv]")
    graph.append("".join(audio_parts) + f"concat=n={len(audio_parts)}:v=0:a=1[outa]")

    expected = duration + len(clean_times) * pause
    preset, crf = encoder_settings(fast_mode)
    args = [*inputs, "-filter_complex_threads", filter_threads, "-filter_complex", ";".join(graph),
            "-map", "[outv]", "-map", "[outa]", "-t", str(expected),
            "-c:v", "libx264", "-preset", preset, "-crf", crf, "-threads", ffmpeg_threads,
            "-c:a", "aac", "-b:a", "192k", "-movflags", "+faststart", target_path]
    encode(args, scratch, on_position)


def render(video, rows, moment, path, scratch, on_position, gameplay=None,
           gameplay_position="bottom", banner=None, banner_times=None, banner_seconds=5):
    import os
    fast_mode = os.getenv("FAST_MODE", "1").strip().lower() not in ("0", "false", "no", "off")
    width, height = output_size(fast_mode)
    preset, crf = encoder_settings(fast_mode)
    ffmpeg_threads = str(max(1, min(4, int(os.getenv("FFMPEG_THREADS", "2")))))
    filter_threads = str(max(1, min(2, int(os.getenv("FFMPEG_FILTER_THREADS", "1")))))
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

    game_index = None
    if gameplay is not None:
        game_index = 1 if audio_map == "0:a:0" else 2
        inputs += ["-stream_loop", "-1", "-i", gameplay]

    graph = _main_graph(game_index, gameplay_position, fast_mode)
    schedule = list(banner_times or []) if banner else []
    if banner and schedule:
        base_path = scratch / (path.stem + "-base.mp4")
        expected = duration + len(schedule) * max(1 / 30, float(banner_seconds))
        base_progress = lambda position: on_position(position / max(duration, 0.001) * expected * 0.75)
        encode([*inputs, "-t", str(duration), "-filter_complex_threads", filter_threads, "-filter_complex", graph,
                "-map", "[out]", "-map", audio_map, "-c:v", "libx264", "-preset", preset,
                "-crf", crf, "-threads", ffmpeg_threads, "-c:a", "aac", "-b:a", "192k",
                "-movflags", "+faststart", base_path], scratch, base_progress,
               remote=isinstance(video, RemoteVideo))
        def banner_progress(position):
            on_position(expected * 0.75 + position / max(expected, 0.001) * expected * 0.25)
        insert_banner_pauses(base_path, banner, path, duration, schedule, banner_seconds,
                             scratch, banner_progress)
        base_path.unlink(missing_ok=True)
    else:
        encode([*inputs, "-t", str(duration), "-filter_complex_threads", filter_threads, "-filter_complex", graph,
                "-map", "[out]", "-map", audio_map, "-c:v", "libx264", "-preset", preset,
                "-crf", crf, "-threads", ffmpeg_threads, "-c:a", "aac", "-b:a", "192k",
                "-movflags", "+faststart", path], scratch, on_position,
               remote=isinstance(video, RemoteVideo))

    seek = min(1, duration / 3)
    ffmpeg("-ss", str(seek), "-i", path, "-frames:v", "1", "-vf", "scale=270:480",
           "-q:v", "3", path.with_suffix(".jpg"))
