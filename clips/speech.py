import html
import json
import math
import os
import re
import sys
import time
import wave
from array import array

from .media import Problem, ffmpeg


def words_between(text, start, end):
    parts = text.split()
    if not parts or end <= start:
        return []
    step = (end - start) / len(parts)
    return [{"s": round(start + step*i, 3), "e": round(start + step*(i+1), 3), "t": t}
            for i, t in enumerate(parts)]


def phrase(words, exact):
    return {"start": words[0]["s"], "end": words[-1]["e"], "words": words, "timed": exact,
            "text": " ".join(w["t"] for w in words)}


def json_cues(data):
    rows = []
    events = [ev for ev in data["events"] if (ev.get("segs") and
              any(s.get("utf8", "").strip() for s in ev["segs"]))]
    for i, ev in enumerate(events):
        start = ev["tStartMs"] / 1000
        end = start + ev.get("dDurationMs", 0) / 1000
        if i + 1 < len(events):
            end = min(end, events[i+1]["tStartMs"] / 1000)
        segs = [s for s in ev["segs"] if s.get("utf8", "").strip()]
        timed = all("tOffsetMs" in seg for seg in segs[1:]) and all(
            len(s["utf8"].split()) == 1 for s in segs)
        if not timed:
            tokens = words_between(" ".join(s["utf8"].strip() for s in segs), start, end)
        else:
            tokens = []
            for j, seg in enumerate(segs):
                left = start + seg.get("tOffsetMs", 0) / 1000
                right = start + segs[j+1].get("tOffsetMs", 0) / 1000 if j+1 < len(segs) else end
                tokens.extend(words_between(seg["utf8"], left, min(end, right)))
        if tokens:
            rows.append(phrase(tokens, timed))
    return rows


def timestamp(value):
    parts = [float(x) for x in value.replace(",", ".").split(":")]
    return sum(x * 60**i for i, x in enumerate(reversed(parts)))


def text_cues(raw):
    rows = []
    for block in re.split(r"\n\s*\n", raw.strip().replace("\r", "")):
        lines = block.splitlines()
        idx = next((i for i, line in enumerate(lines) if "-->" in line), None)
        if idx is None:
            continue
        left, right = lines[idx].split("-->", 1)
        start, end = timestamp(left.strip()), timestamp(right.strip().split()[0])
        content = html.unescape(re.sub(r"<[^>]*>", "", " ".join(lines[idx+1:])))
        tokens = words_between(content, start, end)
        if tokens:
            rows.append(phrase(tokens, False))
    return rows


def subtitle_language():
    """SUBTITLE_LANG: ru (по умолчанию), en и т.п., либо auto — определять язык автоматически."""
    value = os.getenv("SUBTITLE_LANG", "ru").strip().lower()
    return None if value in ("", "auto") else value


def captions(path, duration):
    if path is None:
        return []
    raw = path.read_text(encoding="utf-8-sig")
    rows = json_cues(json.loads(raw)) if path.suffix == ".json3" else text_cues(raw)
    clean = []
    for row in sorted(rows, key=lambda r: r["start"]):
        left = clean[-1]["end"] if clean else 0
        if not 0 <= row["start"] < row["end"] or row["start"] >= duration:
            continue
        words = []
        for word in row["words"]:
            s, e = max(left, word["s"]), min(duration, word["e"])
            if e > s and word["t"].strip():
                words.append({**word, "s": s, "e": e})
                left = e
        if words:
            clean.append(phrase(words, row["timed"]))
    return clean


class Recognizer:
    def __init__(self, model, device, log, progress):
        self.progress = progress
        self.model_name = model
        self.device = device
        self.log = log
        self.instance = None

    def _run(self, audio, device, offset, duration):
        from faster_whisper import WhisperModel
        if self.instance is None:
            self.log(f"Загружаю Whisper {self.model_name} ({device}). Первый запуск требует интернета.")
            self.instance = WhisperModel(self.model_name, device=device,
                                         compute_type="int8" if device == "cpu" else "float16",
                                         cpu_threads=max(1, min(4, int(os.getenv("WHISPER_CPU_THREADS", "2")))),
                                         num_workers=1)
        segments, _ = self.instance.transcribe(str(audio), word_timestamps=True, vad_filter=True,
                                                beam_size=1, language=subtitle_language())
        phrases = []
        started = time.monotonic()
        for segment in segments:
            if duration and segment.end > 0:
                done = min(duration, segment.end)
                eta = (time.monotonic()-started) * (duration-done) / done
                self.progress.update("whisper", f"Распознавание · {round(100*done/duration)}%",
                                     done, duration, eta, throttle=True)
            words = []
            for w in segment.words or []:
                if w.word.strip() and w.end > w.start:
                    words.extend(words_between(w.word, offset+w.start, offset+w.end))
            if words:
                phrases.append(phrase(words, True))
        return phrases

    def run(self, audio, offset=0, duration=None):
        try:
            if self.device == "auto":
                import ctranslate2
                self.device = "cuda" if ctranslate2.get_cuda_device_count() else "cpu"
            try:
                return self._run(audio, self.device, offset, duration)
            except (RuntimeError, OSError) as exc:
                if self.device != "cuda":
                    raise
                self.log("GPU недоступен для Whisper. Продолжаю на процессоре.")
                self.device, self.instance = "cpu", None
                return self._run(audio, "cpu", offset, duration)
        except ImportError as exc:
            raise Problem("Для распознавания установите зависимости из requirements.txt.") from exc
        except Exception as exc:
            raise Problem("Whisper не смог обработать аудио. Проверьте интернет при первой загрузке "
                          f"модели, свободную память и место на диске. Детали: {exc}") from exc


def audio_track(video, scratch):
    path = scratch / "audio.wav"
    ffmpeg("-i", video, "-map", "0:a:0", "-vn", "-ac", "1", "-ar", "16000",
           "-c:a", "pcm_s16le", path)
    return path


def energy_curve(audio):
    # Локальная громкость по секундам. Читаем WAV кусками, чтобы не держать стрим в памяти.
    levels = []
    with wave.open(str(audio)) as wav:
        while block := wav.readframes(wav.getframerate()):
            samples = array("h")
            samples.frombytes(block)
            if sys.byteorder != "little":
                samples.byteswap()
            subset = samples[::16]
            power = sum(x*x for x in subset) / max(1, len(subset))
            levels.append(round(10 * math.log10(1 + power), 2))
    return levels


def utterances(rows):
    result, words = [], []
    precise = True

    def flush():
        nonlocal words, precise
        if words:
            result.append(phrase(words, precise))
        words, precise = [], True

    for row in rows:
        if words and (row["start"] - words[-1]["e"] >= 0.55 or
                      row["end"] - words[0]["s"] > 12):
            flush()
        for word in row["words"]:
            if words and word["s"] - words[-1]["e"] >= 0.55:
                flush()
            words.append(word)
            precise = precise and row["timed"]
            if re.search(r"[.!?…][»”'\"]?$", word["t"]):
                flush()
    flush()
    return result
