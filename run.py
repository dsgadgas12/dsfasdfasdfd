"""Точка входа этапа 1. Все относительные пути файлов принимает из текущей папки."""
import argparse
import json
import math
import os
import time
import shutil
import sys
from datetime import datetime
from pathlib import Path
from tempfile import TemporaryDirectory, mkdtemp

from clips.media import Problem, RangeUnavailable, RemoteVideo, check_tools, ffmpeg, inspect_source, save, source
from clips.moments import part_duration_options, select, split_by_duration, split_parts
from clips.progress import Progress
from clips.render import banner_schedule, render
from clips.speech import Recognizer, audio_track, captions, energy_curve, utterances

ROOT = Path(__file__).resolve().parent


def run(value, output, count, model, device, llm, log, parts=None, notify=None,
        whole=False, part_seconds=None, gameplay=None, gameplay_position="bottom",
        banner=None, banner_count=0, banner_seconds=5, banner_times=None):
    progress = Progress(log, notify)
    check_tools()
    output.mkdir(parents=True, exist_ok=True)
    delivered = []
    sequential_mode = bool(whole or parts or part_seconds)
    if whole and (parts or part_seconds):
        raise Problem("Выберите один режим: целиком или по частям.")
    if parts and part_seconds:
        raise Problem("Выберите количество частей или длительность каждой части.")
    if parts is not None and not 2 <= parts <= 100:
        raise Problem("Количество частей должно быть от 2 до 100.")
    if part_seconds is not None and (not math.isfinite(part_seconds) or part_seconds < 30):
        raise Problem("Длительность части должна быть не меньше 30 секунд.")
    if banner_count < 0 or banner_count > 10:
        raise Problem("Количество показов баннера должно быть от 0 до 10.")
    if banner_count and not banner:
        raise Problem("Для показа баннера загрузите рекламное видео.")
    if banner and not Path(banner).is_file():
        raise Problem("Файл рекламного баннера не найден.")
    banner_ext = Path(banner).suffix.lower() if banner else ""
    allowed_banner_exts = (".png", ".jpg", ".jpeg", ".webp", ".mp4", ".mov", ".mkv", ".webm", ".m4v", ".avi")
    if banner and banner_ext not in allowed_banner_exts:
        raise Problem("Баннер должен быть видео MP4/MOV/MKV/WebM или изображением PNG/JPG/WebP.")
    if gameplay and not Path(gameplay).is_file():
        raise Problem("Файл игрового видео не найден.")
    if not math.isfinite(banner_seconds) or banner_seconds < 1 or banner_seconds > 30:
        raise Problem("Длительность показа баннера должна быть от 1 до 30 секунд.")
    if gameplay_position not in ("top", "bottom"):
        raise Problem("Положение игрового видео: top или bottom.")
    gameplay = Path(gameplay).resolve() if gameplay else None
    banner = Path(banner).resolve() if banner else None
    job = Path(mkdtemp(prefix=".working-", dir=output))
    name = datetime.now().strftime("%Y%m%d-%H%M%S") + "-" + job.name.removeprefix(".working-")
    final = output / name
    try:
        with TemporaryDirectory(dir=job) as tmp:
            work = Path(tmp)
            progress.update("source", "1/4 · Проверяю источник…")
            video, subtitle_path, meta = source(value, work, job, log, progress,
                                                parts=sequential_mode)
            mode_name = "whole" if whole else "duration_parts" if part_seconds else "parts" if parts else "highlights"
            key = [mode_name, part_seconds, bool(subtitle_path), model, device, llm,
                   bool(gameplay), bool(banner), banner_count, banner_seconds,
                   meta.get("download_mode", "local")]
            timings = []
            for history in sorted(output.glob("*/timings.json"), reverse=True)[:20]:
                try:
                    sample = json.loads(history.read_text(encoding="utf-8"))
                    if sample["key"] == key:
                        timings.append(sample)
                        if len(timings) == 3:
                            break
                except (ValueError, OSError, KeyError):
                    continue
            if timings:
                from statistics import median
                projected = []
                for sample in timings:
                    render_length = meta["duration"] if sequential_mode else min(
                        meta["duration"], count * sample["mean_clip"])
                    if banner:
                        clip_estimate = (int(math.ceil(meta["duration"] / part_seconds)) if part_seconds
                                         else parts if parts else 1 if whole else count)
                        render_length += clip_estimate * banner_count * banner_seconds
                    projected.append(sample["analysis_per_second"] * meta["duration"] +
                                     sample["render_per_second"] * render_length)
                progress.predict(median(projected))
            analysis_start = time.monotonic()
            progress.update("speech", "2/4 · Читаю субтитры и анализирую звук…")
            audio = None
            recognizer = Recognizer(model, device, log, progress)
            try:
                rows = captions(subtitle_path, meta["duration"])
            except (ValueError, TypeError, KeyError, IndexError, OSError):
                log("Не удалось разобрать субтитры. Использую Whisper.")
                rows = []
            meta["transcript_source"] = subtitle_path.suffix[1:] if rows else ("not_needed" if sequential_mode else "whisper")
            if isinstance(video, RemoteVideo):
                if rows:
                    log("Субтитры получены. Выбираю моменты до загрузки видео.")
                elif not sequential_mode:
                    try:
                        track = video.analysis_audio()
                    except Problem:
                        track = None
                    if track is None:
                        log("Отдельная звуковая дорожка недоступна. Переход к полной записи.")
                        video = video.full()
                    else:
                        audio = audio_track(track, work)
                else:
                    log("Режим целиком/по частям: пропускаю распознавание речи для ускорения.")
            if audio is None and not isinstance(video, RemoteVideo) and not sequential_mode:
                audio = audio_track(video, work)
            if not rows and not sequential_mode:
                rows = recognizer.run(audio, duration=meta["duration"])
            if not rows and not sequential_mode:
                raise Problem("Речь не найдена. Попробуйте запись с разборчивой речью или выберите режим целиком/по частям.")
            rows = utterances(rows)
            if whole:
                progress.update("select", "3/4 · Готовлю полную запись без разделения…")
                moments = [{"start": 0.0, "end": meta["duration"], "hook": "Полная запись",
                            "reason": "Весь исходный ролик без разделения.", "method": "whole"}]
            elif part_seconds:
                progress.update("select", f"3/4 · Делю запись на части примерно по {part_seconds / 60:g} мин…")
                moments = split_by_duration(rows, meta["duration"], part_seconds)
            elif parts:
                progress.update("select", f"3/4 · Делю запись по порядку. Число частей — {parts}…")
                moments = split_parts(rows, meta["duration"], parts)
            else:
                message = "по речи и громкости" if audio else "по готовым субтитрам"
                progress.update("select", f"3/4 · Ищу законченные моменты {message}…")
                moments = select(rows, energy_curve(audio) if audio else [], meta["duration"], count, llm, log)
            meta["output_mode"] = mode_name
            meta["part_duration_seconds"] = part_seconds
            meta["part_count"] = len(moments) if sequential_mode and not whole else None
            meta["used_audio_peaks"] = bool(audio) and not sequential_mode
            meta["gameplay_enabled"] = bool(gameplay)
            meta["banner_enabled"] = bool(banner)
            if rows:
                save(job / "transcript.json", rows)

            for moment in moments:
                moment["banner_times"] = banner_schedule(
                    moment["end"] - moment["start"], banner_count if banner else 0,
                    banner_times if banner else None)
                moment["banner_count"] = len(moment["banner_times"])
            total_seconds = sum(m["end"] - m["start"] +
                                len(m["banner_times"]) * banner_seconds for m in moments)
            completed = 0.0
            render_start = time.monotonic()
            for i, moment in enumerate(moments, 1):
                label = f"4/4 · Клип {i} из {len(moments)}"
                progress.update("render", label + " · начинаю сборку")
                start, end = moment["start"], moment["end"]
                clip_duration = end - start
                clip_output_duration = clip_duration + len(moment["banner_times"]) * banner_seconds
                selected = [r for r in rows if r["start"] < end and r["end"] > start]
                moment["caption_timing"] = "word"
                fast_mode = os.getenv("FAST_MODE", "1").strip().lower() not in ("0", "false", "no", "off")
                needs_refinement = not sequential_mode and any(not r["timed"] for r in selected)
                if needs_refinement and fast_mode:
                    moment["caption_timing"] = "estimated"
                    log("Быстрый режим: пропускаю повторное распознавание выбранного фрагмента.")
                elif needs_refinement:
                    log("Уточняю время слов в выбранном отрывке…")
                    piece = work / "piece.wav"
                    try:
                        if audio or not isinstance(video, RemoteVideo):
                            ffmpeg("-ss", str(start), "-i", audio or video, "-t", str(clip_duration),
                                   "-map", "0:a:0", "-vn", "-ac", "1", "-ar", "16000", piece)
                        else:
                            video.audio_piece(start, end, piece)
                        refined = recognizer.run(piece, offset=start, duration=clip_duration)
                    except Problem as exc:
                        log(str(exc))
                        refined = []
                    if refined:
                        selected = refined
                    else:
                        moment["caption_timing"] = "estimated"
                        log("Оставляю субтитры источника с приблизительной подсветкой слов.")
                clip_name = f"clip-{i:02d}"

                def report(position):
                    done = completed + min(position, clip_output_duration)
                    elapsed = time.monotonic() - render_start
                    eta = elapsed * (total_seconds-done) / done if done >= 1 and elapsed >= 1 else None
                    message = f"{label} · сборка {round(100*done/total_seconds)}%"
                    progress.update("render", message, done, total_seconds, eta, throttle=True)

                target = job / (clip_name + ".mp4")
                render_args = {"gameplay": gameplay, "gameplay_position": gameplay_position,
                               "banner": banner, "banner_times": moment["banner_times"],
                               "banner_seconds": banner_seconds}
                if isinstance(video, RemoteVideo):
                    log(f"Запрашиваю отрывок {start:.1f}–{end:.1f} с и собираю MP4…")
                    try:
                        render(video, selected, moment, target, work, report, **render_args)
                    except RangeUnavailable:
                        log("Выборочное чтение не удалось. Скачиваю исходник один раз для оставшихся клипов.")
                        video = video.full()
                        render(video, selected, moment, target, work, report, **render_args)
                else:
                    render(video, selected, moment, target, work, report, **render_args)
                completed += clip_output_duration
                elapsed = time.monotonic() - render_start
                progress.predict(max(0, total_seconds-completed) * elapsed / completed)
                moment.update(file=clip_name + ".mp4", preview=clip_name + ".jpg")
                final.mkdir(exist_ok=True)
                target.with_suffix(".jpg").replace(final / moment["preview"])
                ready = target.replace(final / moment["file"])
                delivered.append(moment)
                save(job / "moments.tmp", delivered)
                (job / "moments.tmp").replace(final / "moments.json")
                progress.update("clip_ready", f"Клип {i} уже можно открыть: {ready}",
                                i, len(moments), clip_path=ready)
            save(job / "metadata.json", meta)
            save(job / "timings.json", {"key": key,
                 "mean_clip": sum(m["end"] - m["start"] for m in moments) / len(moments),
                 "analysis_per_second": (render_start-analysis_start) / meta["duration"],
                 "render_per_second": (time.monotonic()-render_start) / total_seconds})
        for item in job.iterdir():
            item.replace(final / item.name)
        progress.update("ready", "Все клипы готовы.", len(moments), len(moments), 0)
        return final
    finally:
        shutil.rmtree(job, ignore_errors=True)


def duration_text(seconds):
    total = int(round(seconds))
    return f"{total // 60}:{total % 60:02d}"


def main():
    parser = argparse.ArgumentParser(description="Нарезка стрима в вертикальные клипы")
    parser.add_argument("source", nargs="?", help="Ссылка YouTube или путь к видеофайлу")
    modes = parser.add_mutually_exclusive_group()
    modes.add_argument("--parts", type=int, choices=range(2, 101), metavar="N",
                       help="Разделить всю запись на N частей (2–100)")
    modes.add_argument("--part-minutes", type=float, help="Длительность каждой части в минутах")
    modes.add_argument("--whole", action="store_true", help="Сохранить всю запись одним видео")
    modes.add_argument("--ask-parts", action="store_true", help="Спросить количество частей")
    modes.add_argument("--ask-part-duration", action="store_true", help="Выбрать длительность каждой части")
    parser.add_argument("--ask-mode", action="store_true", help="Выбрать: целиком, по частям или лучшие моменты")
    parser.add_argument("--open", action="store_true", help="Открыть папку результата в Windows")
    parser.add_argument("--output", type=Path, default=ROOT / "results", help="Папка результатов")
    parser.add_argument("--count", type=int, choices=range(1, 11), default=6, help="До скольких клипов (1–10)")
    parser.add_argument("--model", choices=["tiny", "base", "small", "medium"], default="small")
    parser.add_argument("--device", choices=["auto", "cpu", "cuda"], default="auto")
    parser.add_argument("--llm", default="auto", help="auto, off или имя локальной модели Ollama")
    parser.add_argument("--gameplay", type=Path, help="Необязательное игровое видео для нижней половины кадра")
    parser.add_argument("--gameplay-position", choices=["top", "bottom"], default="bottom")
    parser.add_argument("--banner", type=Path, help="Необязательный рекламный видеобаннер MP4/MOV/MKV/WebM (или изображение)")
    parser.add_argument("--banner-count", type=int, default=0, help="Сколько раз показать баннер (0–10)")
    parser.add_argument("--banner-seconds", type=float, default=5, help="Сколько секунд держать паузу с баннером")
    args = parser.parse_args()
    try:
        value = args.source or input("Вставьте ссылку на YouTube или путь к видео и нажмите Enter:\n> ")
        value = value.strip().strip('"').strip()
        if not value:
            raise Problem("Пустая строка. Вставьте ссылку или путь к видео.")

        parts = args.parts
        part_seconds = args.part_minutes * 60 if args.part_minutes is not None else None
        whole = args.whole
        if args.ask_mode:
            if args.parts or args.part_minutes or args.whole or args.ask_parts or args.ask_part_duration:
                raise Problem("Не сочетайте --ask-mode с другими режимами.")
            info = inspect_source(value)
            print(f"Длительность видео: {duration_text(info['duration'])}")
            print("1 — оставить целиком")
            print("2 — разделить на части")
            print("3 — найти лучшие моменты")
            choice = input("Ваш выбор [1/2/3]: ").strip()
            if choice == "1":
                whole = True
            elif choice == "2":
                options = part_duration_options(info["duration"])
                for index, option in enumerate(options, 1):
                    last = duration_text(option["last_seconds"])
                    print(f"{index} — по {option['label']}: {option['count']} частей, последняя около {last}")
                prompt = "Номер варианта" if options else "Длительность одной части в минутах"
                raw = input(prompt + " (можно ввести своё число минут): ").strip().replace(",", ".")
                try:
                    selected = int(raw)
                    if options and str(selected) == raw and 1 <= selected <= len(options):
                        part_seconds = options[selected - 1]["seconds"]
                    else:
                        part_seconds = float(raw) * 60
                except ValueError:
                    part_seconds = float(raw) * 60
            elif choice != "3":
                raise Problem("Выберите 1, 2 или 3.")
        elif args.ask_part_duration:
            info = inspect_source(value)
            print(f"Длительность видео: {duration_text(info['duration'])}")
            options = part_duration_options(info["duration"])
            for index, option in enumerate(options, 1):
                last = duration_text(option["last_seconds"])
                print(f"{index} — по {option['label']}: {option['count']} частей, последняя около {last}")
            raw = input("Номер варианта или своя длительность в минутах: ").strip().replace(",", ".")
            try:
                selected = int(raw)
                if options and str(selected) == raw and 1 <= selected <= len(options):
                    part_seconds = options[selected - 1]["seconds"]
                else:
                    part_seconds = float(raw) * 60
            except ValueError:
                part_seconds = float(raw) * 60
        elif args.ask_parts:
            try:
                parts = int(input("На сколько частей разделить запись? [2–100]: "))
            except ValueError:
                raise Problem("Введите число частей, например 3.")
            if not 2 <= parts <= 100:
                raise Problem("Количество частей должно быть от 2 до 100.")

        if part_seconds is not None and part_seconds < 30:
            raise Problem("Длительность части должна быть не меньше 30 секунд.")
        if args.gameplay and not args.gameplay.is_file():
            raise Problem("Файл игрового видео не найден.")
        if args.banner and not args.banner.is_file():
            raise Problem("Файл баннера не найден.")
        banner_count = args.banner_count
        if args.banner and banner_count == 0:
            banner_count = 2
        if banner_count and not args.banner:
            raise Problem("Укажите рекламное видео или изображение через --banner.")

        opened = False

        def show_first(event):
            nonlocal opened
            if args.open and os.name == "nt" and not opened and event["stage"] == "clip_ready":
                try:
                    os.startfile(str(Path(event["clip_path"]).parent))
                    opened = True
                except OSError:
                    pass

        directory = run(value, args.output.resolve(), args.count, args.model, args.device, args.llm,
                        lambda message: print(message, flush=True), parts=parts, notify=show_first,
                        whole=whole, part_seconds=part_seconds, gameplay=args.gameplay,
                        gameplay_position=args.gameplay_position, banner=args.banner,
                        banner_count=banner_count, banner_seconds=args.banner_seconds)
        print(f"Готово! Клипы и превью находятся в папке:\n{directory}")
        return 0
    except (Problem, OSError, EOFError, ValueError) as exc:
        print(f"Не удалось завершить задание. {exc}", file=sys.stderr)
        return 1
    except KeyboardInterrupt:
        print("Остановлено. Временные файлы удалены.", file=sys.stderr)
        return 130


if __name__ == "__main__":
    sys.exit(main())
