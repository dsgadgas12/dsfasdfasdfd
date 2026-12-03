import asyncio, logging, math, os, shutil, tempfile, threading, time
from logging.handlers import RotatingFileHandler
from pathlib import Path
from dotenv import load_dotenv
from telegram import InlineKeyboardButton as B, InlineKeyboardMarkup as K
from telegram.error import TelegramError, BadRequest, RetryAfter, NetworkError, TimedOut
from telegram.request import HTTPXRequest
from telegram.ext import Application, CommandHandler, CallbackQueryHandler, MessageHandler, ContextTypes, filters
from clips.media import Problem, inspect_source, command, ffmpeg
from clips.moments import part_duration_options, planned_part_count
from run import run as engine

ROOT=Path(__file__).resolve().parent; KEY="job"
WORK_ROOT=Path(os.getenv("BOT_WORK_DIR",str(ROOT))).expanduser()
TMP=WORK_ROOT/".bot_jobs"; OUT=WORK_ROOT/"results"/"telegram"
LOG_ROOT=Path(os.getenv("BOT_LOG_DIR",str(WORK_ROOT))).expanduser(); LOG_ROOT.mkdir(parents=True,exist_ok=True)
DL=20*1024*1024; UL=50*1024*1024; LOCAL_UL=2000*1024*1024
VID={".mp4",".mov",".mkv",".webm",".m4v",".avi"}; IMG={".png",".jpg",".jpeg",".webp"}
# Не пишем URL Telegram API в лог: в URL содержится секретный токен бота.
for old_log in LOG_ROOT.glob("bot.log*"):
 try: old_log.unlink()
 except OSError: pass
logging.basicConfig(level=logging.INFO,handlers=[
 logging.StreamHandler(),RotatingFileHandler(LOG_ROOT/"bot.log",maxBytes=2*1024*1024,backupCount=1,encoding="utf-8")])
for noisy in ("httpx","httpcore","telegram","telegram.ext"):
 logging.getLogger(noisy).setLevel(logging.WARNING)
log=logging.getLogger("bot")
RETENTION_SECONDS=6*3600
ACTIVE_PATHS=set(); ACTIVE_LOCK=threading.Lock()

def fmt(x):
 n=int(x); h,r=divmod(n,3600); m,s=divmod(r,60)
 return f"{h}:{m:02}:{s:02}" if h else f"{m}:{s:02}"
def S(c): return c.user_data.get(KEY)
def kb(rows): return K([[B(t,callback_data=d) for t,d in row] for row in rows])
def gkb(): return kb([[("Без игрового фона","g:off")],[("Готовый игровой фон","g:default")],[("Загрузить свой игровой ролик","g:upload")],[("Отмена","cancel")]])
def bkb(): return kb([[("Без баннера","b:off")],[("Загрузить видеобаннер","b:upload")],[("Отмена","cancel")]])
def wd(uid):
 p=TMP/str(uid); p.mkdir(parents=True,exist_ok=True); return Path(tempfile.mkdtemp(dir=p))
def clear(c):
 s=c.user_data.pop(KEY,None)
 if s and not s.get("busy"):
  work=Path(s.get("work","")); shutil.rmtree(work,ignore_errors=True)
  try: work.parent.rmdir()
  except OSError: pass

def cleanup_stale():
 now=time.time()
 for root in (TMP,OUT):
  if not root.exists(): continue
  for user_dir in list(root.iterdir()):
   if not user_dir.is_dir():
    try: user_dir.unlink()
    except OSError: pass
    continue
   for job_dir in list(user_dir.iterdir()):
    try:
     with ACTIVE_LOCK: active=job_dir.resolve() in ACTIVE_PATHS
     if job_dir.is_dir() and not active and now-job_dir.stat().st_mtime>RETENTION_SECONDS:
      shutil.rmtree(job_dir,ignore_errors=True)
     elif job_dir.is_file() and now-job_dir.stat().st_mtime>RETENTION_SECONDS:
      job_dir.unlink(missing_ok=True)
    except OSError: pass
   try: user_dir.rmdir()
   except OSError: pass

async def cleanup_loop():
 while True:
  await asyncio.sleep(60*60)
  await asyncio.to_thread(cleanup_stale)

def compress_for_telegram(path, limit_bytes):
 """Compress an oversized clip only when the cloud Bot API limit requires it."""
 duration=float(command(["ffprobe","-v","error","-show_entries","format=duration","-of","default=nw=1:nk=1",path]).strip())
 if duration<=0: return None
 target_bytes=int(limit_bytes*0.90)
 total_bps=int(target_bytes*8/duration)
 video_bps=max(220_000,min(6_000_000,total_bps-96_000))
 output=Path(path).with_name(Path(path).stem+".telegram.mp4")
 try:
  ffmpeg("-i",path,"-map","0:v:0","-map","0:a:0?",
         "-vf","scale=720:1280:force_original_aspect_ratio=decrease:force_divisible_by=2",
         "-c:v","libx264","-preset",("ultrafast" if os.getenv("FAST_MODE","1").strip().lower() not in ("0","false","no","off") else "veryfast"),"-b:v",str(video_bps),
         "-maxrate",str(video_bps),"-bufsize",str(video_bps*2),"-pix_fmt","yuv420p",
         "-c:a","aac","-b:a","96k","-threads",str(max(1,min(4,int(os.getenv("FFMPEG_THREADS","2"))))),"-movflags","+faststart",output)
  if output.is_file() and output.stat().st_size<=limit_bytes:
   return output
 except Exception:
  output.unlink(missing_ok=True)
  raise
 output.unlink(missing_ok=True)
 return None

async def dl(u,c,m,path):
 size=getattr(m,"file_size",None)
 if size is not None and size>DL and not c.application.bot_data["local"]:
  await u.effective_message.reply_text("Файл больше 20 МБ. Пришли ссылку на YouTube или настрой Local Bot API Server для больших файлов."); return False
 try:
  f=await c.bot.get_file(m.file_id); await f.download_to_drive(custom_path=path); return True
 except TelegramError as e:
  await u.effective_message.reply_text(f"Не удалось скачать файл: {str(e)[:300]}"); return False

async def start(u,c):
 s=S(c)
 if s and s.get("busy"): await u.effective_message.reply_text("Задание уже обрабатывается."); return
 clear(c)
 await u.effective_message.reply_text("Привет! Пришли видео файлом или ссылку на YouTube.\n\nЯ предложу оставить его целиком, разделить на части по 2,5 / 5 / 10 минут или найти лучшие моменты. Потом можно добавить игровой фон и свой рекламный баннер.\n\nВо время видеобаннера оба видеослоя замирают, рекламный ролик проигрывается поверх стоп-кадра, затем основное видео продолжается.\n/cancel — отменить настройку.")
async def help_cmd(u,c):
 await u.effective_message.reply_text(
  "Как пользоваться ботом:\n"
  "1. Пришли видео файлом или ссылку на YouTube.\n"
  "2. Выбери: оставить целиком, разделить на части или найти лучшие моменты.\n"
  "3. По желанию добавь игровой фон — готовый или свой.\n"
  "4. По желанию загрузи рекламный баннер и выбери число показов и длительность паузы.\n"
  "5. Нажми «Начать обработку».\n\n"
  "Во время рекламной паузы оба видеослоя замирают, рекламный ролик проигрывается поверх стоп-кадра, затем исходное видео продолжается.\n"
  "/cancel — отменить настройку текущего задания."
 )

async def cancel(u,c):
 s=S(c)
 if s and s.get("busy"): await u.effective_message.reply_text("Обработка уже запущена."); return
 clear(c); await u.effective_message.reply_text("Настройка отменена.")
async def source(u,c,src,work=None):
 old=S(c)
 if old and old.get("busy"):
  if work: shutil.rmtree(work,ignore_errors=True)
  await u.effective_message.reply_text("Дождись завершения текущего задания."); return
 clear(c); work=work or wd(u.effective_user.id)
 s={"source":src,"work":str(work),"busy":False,"wait":None,"mode":None,"part":None,"count":6,"game":None,"banner":None,"ads":0,"adsec":5}
 c.user_data[KEY]=s
 msg=await u.effective_message.reply_text("Проверяю видео...")
 try: info=await asyncio.to_thread(inspect_source,src)
 except Exception as e:
  clear(c); await msg.edit_text(f"Не удалось прочитать видео: {e}"); return
 s["title"]=info.get("title") or "Видео"; s["duration"]=float(info["duration"])
 await msg.edit_text(f"{s['title']}\nДлительность: {fmt(s['duration'])}\n\nКак обработать?",
  reply_markup=kb([[("Оставить целиком","m:whole")],[("Разделить на части","m:parts")],[("Лучшие моменты","m:highlights")],[("Отмена","cancel")]]))

async def video(u,c,m,name):
 s=S(c)
 if s and s.get("busy"): await u.effective_message.reply_text("Идёт обработка."); return
 if s and s.get("wait")=="banner":
  ex=Path(name or "ad.mp4").suffix.lower() or ".mp4"
  if ex not in VID:
   await u.effective_message.reply_text("Нужен рекламный видеоролик MP4, MOV, MKV или WebM. Пришли его как видео или как файл."); return
  p=Path(s["work"])/("ad-banner"+ex)
  if await dl(u,c,m,p):
   s["banner"]=str(p); s["wait"]=None
   await u.effective_message.reply_text("Рекламное видео загружено. Сколько раз показывать его на каждом готовом ролике?",
    reply_markup=kb([[ ("1","n:1"),("2","n:2"),("3","n:3") ],[("Своё количество","n:custom")]]))
  return
 if s and s.get("wait")=="game":
  ex=Path(name or "game.mp4").suffix.lower() or ".mp4"
  if ex not in VID: await u.effective_message.reply_text("Игровое видео должно быть MP4/MOV/MKV/WebM."); return
  p=Path(s["work"])/("game"+ex)
  if await dl(u,c,m,p):
   s["game"]=str(p); s["wait"]=None
   await u.effective_message.reply_text("Добавить рекламный баннер?",reply_markup=bkb())
  return
 work=wd(u.effective_user.id); ex=Path(name or "video.mp4").suffix.lower() or ".mp4"
 if ex not in VID: ex=".mp4"
 p=work/("source"+ex)
 if await dl(u,c,m,p): await source(u,c,str(p),work)
 else: shutil.rmtree(work,ignore_errors=True)

async def photo(u,c,m,name):
 s=S(c)
 if s and s.get("wait")=="banner":
  await u.effective_message.reply_text("Нужен именно рекламный ВИДЕОРОЛИК. Пришли MP4, MOV, MKV или WebM как видео или как файл.")
 else:
  await u.effective_message.reply_text("Для рекламной вставки используется видео, не картинка. Сначала пришли исходное видео и выбери добавление баннера.")

async def onvideo(u,c): 
 v=u.effective_message.video; await video(u,c,v,getattr(v,"file_name",None) or "video.mp4")
async def onphoto(u,c): await photo(u,c,u.effective_message.photo[-1],"banner.jpg")
async def ondoc(u,c):
 d=u.effective_message.document; name=d.file_name or "file"; ex=Path(name).suffix.lower(); mime=(d.mime_type or "").lower()
 if mime.startswith("image/") or ex in IMG: await photo(u,c,d,name)
 elif mime.startswith("video/") or ex in VID: await video(u,c,d,name)
 else: await u.effective_message.reply_text("Пришли видео MP4/MOV/MKV/WebM. Для рекламы нужен видеоролик, не картинка.")

async def summary(msg,s):
 if s["mode"]=="whole": mode="целиком"
 elif s["mode"]=="parts":
  n=planned_part_count(s["duration"],s["part"]); mode=f"части по {s['part']/60:g} мин — {n} файлов"
 else: mode=f"лучшие моменты — до {s['count']} роликов"
 game="нет" if not s["game"] else ("готовый" if Path(s["game"]).resolve()==(ROOT/"assets/gameplay/ball-escape.mp4").resolve() else "свой")
 ads="нет" if not s["banner"] else f"{s['ads']} раза на каждый ролик, по {s['adsec']:g} сек."
 await msg.reply_text(f"Проверь настройки:\nВидео: {s['title']}\nДлительность: {fmt(s['duration'])}\nРежим: {mode}\nИгровой фон: {game}\nВидеобаннер: {ads}\n\nВо время рекламы основной ролик и игровой фон замирают. Если у рекламного видео есть звук, он проигрывается поверх паузы.",
  reply_markup=kb([[("Начать обработку","run")],[("Отмена","cancel")]]))

async def textmsg(u,c):
 t=(u.effective_message.text or "").strip(); s=S(c); w=s.get("wait") if s else None
 if w:
  try:
   if w=="part":
    v=float(t.replace(",", ".")); sec=v*60; n=planned_part_count(s["duration"],sec)
    if not math.isfinite(v) or v<.5 or not 2<=n<=100: raise ValueError
    s["part"]=sec; s["wait"]=None; await u.effective_message.reply_text("Добавить игровой фон?",reply_markup=gkb())
   elif w=="count":
    v=int(t)
    if not 1<=v<=10: raise ValueError
    s["ads"]=v; s["wait"]=None
    await u.effective_message.reply_text("Сколько секунд показывать рекламный ролик?",reply_markup=kb([[("3 сек","sec:3"),("5 сек","sec:5"),("10 сек","sec:10")],[("Своё время","sec:custom")]]))
   else:
    v=float(t.replace(",", "."))
    if not math.isfinite(v) or not 1<=v<=30: raise ValueError
    s["adsec"]=v; s["wait"]=None; await summary(u.effective_message,s)
  except ValueError: await u.effective_message.reply_text("Неверное значение. Проверь диапазон и попробуй ещё раз.")
  return
 if s and s.get("busy"): await u.effective_message.reply_text("Задание обрабатывается."); return
 if s and w=="game": await u.effective_message.reply_text("Пришли игровое видео файлом."); return
 if s and w=="banner": await u.effective_message.reply_text("Пришли рекламный видеоролик MP4/MOV/MKV/WebM."); return
 if t.startswith(("http://","https://","youtu.be/","youtube.com/","www.youtube.com/")): await source(u,c,t)
 elif s: await u.effective_message.reply_text("Выбери кнопку или пришли новую ссылку после /cancel.")
 else: await u.effective_message.reply_text("Пришли видео или ссылку на YouTube.")

async def callback(u,c):
 q=u.callback_query; await q.answer(); d=q.data or ""; s=S(c)
 if d=="cancel":
  if s and s.get("busy"): await q.edit_message_text("Обработка уже запущена.")
  else: clear(c); await q.edit_message_text("Настройка отменена.")
  return
 if not s: await q.edit_message_text("Сессия закончилась. Пришли видео заново."); return
 if s.get("busy"): await q.edit_message_text("Задание уже запущено."); return
 if d=="m:whole": s["mode"]="whole"; await q.edit_message_text("Добавить игровой фон?",reply_markup=gkb()); return
 if d=="m:parts":
  s["mode"]="parts"; opts=part_duration_options(s["duration"])
  rows=[[(f"{x['label']} — {x['count']} частей",f"part:{x['seconds']}")] for x in opts]
  rows += [[("Своя длительность","part:custom")],[("Отмена","cancel")]]
  await q.edit_message_text("Выбери длину одной части:",reply_markup=kb(rows)); return
 if d=="m:highlights":
  s["mode"]="highlights"; await q.edit_message_text("Сколько лучших моментов?",reply_markup=kb([[("3","hl:3"),("6","hl:6"),("10","hl:10")]])); return
 if d.startswith("part:"):
  v=d.split(":")[1]
  if v=="custom": s["wait"]="part"; await q.edit_message_text("Введи длину части в минутах, например 2,5 или 5."); return
  sec=float(v); n=planned_part_count(s["duration"],sec)
  if not 2<=n<=100: await q.edit_message_text("Этот вариант не подходит для длительности видео."); return
  s["part"]=sec; await q.edit_message_text(f"Будет около {n} частей. Добавить игровой фон?",reply_markup=gkb()); return
 if d.startswith("hl:"):
  s["count"]=int(d.split(":")[1]); s["mode"]="highlights"; await q.edit_message_text("Добавить игровой фон?",reply_markup=gkb()); return
 if d=="g:off": s["game"]=None; await q.edit_message_text("Добавить рекламный баннер?",reply_markup=bkb()); return
 if d=="g:default":
  p=ROOT/"assets/gameplay/ball-escape.mp4"
  if not p.is_file(): await q.edit_message_text("Готовый игровой фон не найден в assets/gameplay."); return
  s["game"]=str(p); await q.edit_message_text("Добавить рекламный баннер?",reply_markup=bkb()); return
 if d=="g:upload": s["wait"]="game"; await q.edit_message_text("Пришли игровой ролик MP4/MOV/MKV/WebM."); return
 if d=="b:off": s["banner"]=None; s["ads"]=0; await q.edit_message_text("Баннер выключен."); await summary(q.message,s); return
 if d=="b:upload": s["wait"]="banner"; await q.edit_message_text("Пришли рекламный видеоролик MP4, MOV, MKV или WebM — как видео или как файл. На время его показа основной ролик и игровой фон будут на паузе. Если в рекламе есть звук, он тоже будет звучать."); return
 if d.startswith("n:"):
  v=d.split(":")[1]
  if v=="custom": s["wait"]="count"; await q.edit_message_text("Введи количество показов от 1 до 10 на каждый готовый ролик."); return
  s["ads"]=int(v); await q.edit_message_text("Сколько секунд показывать рекламный ролик?",reply_markup=kb([[("3 сек","sec:3"),("5 сек","sec:5"),("10 сек","sec:10")],[("Своё время","sec:custom")]])); return
 if d.startswith("sec:"):
  v=d.split(":")[1]
  if v=="custom": s["wait"]="adsec"; await q.edit_message_text("Введи длительность рекламы от 1 до 30 секунд. Если ролик короче — он повторится; если длиннее — обрежется."); return
  s["adsec"]=float(v); await summary(q.message,s); return
 if d=="run":
  s["busy"]=True
  await q.edit_message_text("Задание принято. Обработка начнётся в ближайшее время.")
  c.application.create_task(process(q.message,c,s)); return

async def process(msg,c,s):
 s["busy"]=True; uid=msg.chat_id; out=OUT/str(uid); out.mkdir(parents=True,exist_ok=True)
 loop=asyncio.get_running_loop(); progress_active={"yes":True}; progress_state={"last_time":0.0,"last_scheduled":"","last_displayed":""}
 progress_thread_lock=threading.Lock(); progress_async_lock=asyncio.Lock()
 work_path=Path(s.get("work",""))
 with ACTIVE_LOCK:
  if work_path: ACTIVE_PATHS.add(work_path.resolve())
 result=None
 sent_paths=[]; skipped=[]; upload_tasks=[]; scheduled_paths=set(); sent_count=0
 limit=LOCAL_UL if c.application.bot_data["local"] else UL
 upload_sem=asyncio.Semaphore(1)
 async def send_clip(path,index,total):
  nonlocal sent_count
  async with upload_sem:
   upload_path=path
   size=path.stat().st_size if path.exists() else 0
   if not path.exists():
    skipped.append(f"{path.name} (файл не найден перед отправкой)"); return
   if size>limit and not c.application.bot_data["local"]:
    try: upload_path=await asyncio.to_thread(compress_for_telegram,path,limit)
    except Exception as e:
     log.warning("Не удалось сжать %s для Telegram (%s)",path.name,type(e).__name__)
     upload_path=None
    if upload_path is None:
     skipped.append(f"{path.name} ({size/1048576:.1f} МБ — не удалось сжать до лимита Telegram)")
     return
   elif size>limit:
    skipped.append(f"{path.name} ({size/1048576:.1f} МБ — превышен лимит Local Bot API)")
    return
   delivered=False
   for attempt in range(2):
    try:
     with upload_path.open("rb") as f:
      await c.bot.send_video(chat_id=uid,video=f,caption=f"Готовый ролик {index}/{total}",supports_streaming=True,
                             read_timeout=180,write_timeout=180,connect_timeout=30,pool_timeout=30)
     delivered=True; break
    except RetryAfter as e:
     if attempt==0:
      delay=e.retry_after.total_seconds() if hasattr(e.retry_after,"total_seconds") else float(e.retry_after)
      await asyncio.sleep(delay+0.5)
     else: log.warning("Telegram попросил повторить отправку %s, но повтор не удался",path.name)
    except (TimedOut,NetworkError) as e:
     if attempt==0: await asyncio.sleep(2)
     else: log.warning("Сетевая ошибка при отправке %s (%s)",path.name,type(e).__name__)
    except TelegramError as e:
     log.warning("Telegram не принял %s (%s)",path.name,type(e).__name__); break
   if delivered:
    sent_count+=1
    sent_paths.append(path)
    if upload_path!=path: sent_paths.append(upload_path)
   elif upload_path!=path:
    upload_path.unlink(missing_ok=True)
    skipped.append(f"{path.name} (ошибка отправки)")
   else: skipped.append(f"{path.name} (ошибка отправки)")
   await asyncio.sleep(0.25)
 def schedule_upload(path,index,total):
  if path in scheduled_paths: return
  scheduled_paths.add(path)
  upload_tasks.append(asyncio.create_task(send_clip(path,index,total)))
 async def update_progress(text):
  async with progress_async_lock:
   if not progress_active["yes"] or not text or text==progress_state["last_displayed"]: return
   try:
    await msg.edit_text(text)
    progress_state["last_displayed"]=text
   except BadRequest as e:
    if "message is not modified" not in str(e).lower():
     log.warning("Не удалось обновить статус Telegram (%s)",type(e).__name__)
   except TelegramError as e:
    log.warning("Ошибка обновления статуса Telegram (%s)",type(e).__name__)
 def notify(event):
  if event.get("stage")=="clip_ready" and event.get("clip_path"):
   path=Path(event["clip_path"])
   index=int(event.get("done",1)); total=int(event.get("total",index))
   try: loop.call_soon_threadsafe(schedule_upload,path,index,total)
   except RuntimeError: pass
  text=event.get("message")
  if not text: return
  now=time.monotonic()
  with progress_thread_lock:
   if not progress_active["yes"] or now-progress_state["last_time"]<3.5: return
   if text==progress_state["last_scheduled"]: return
   progress_state["last_time"]=now; progress_state["last_scheduled"]=text
  try: loop.call_soon_threadsafe(lambda:c.application.create_task(update_progress(text)))
  except RuntimeError: pass
 try:
  await msg.edit_text("Обработка началась. Включён быстрый режим: готовые части будут приходить в Telegram по мере готовности.")
  progress_state["last_displayed"]="Обработка началась. Включён быстрый режим: готовые части будут приходить в Telegram по мере готовности."
  async with c.application.bot_data["sem"]:
   fast_mode=os.getenv("FAST_MODE","1").strip().lower() not in ("0","false","no","off")
   model=os.getenv("WHISPER_MODEL", "tiny" if fast_mode else "base").strip() or ("tiny" if fast_mode else "base")
   result=await asyncio.to_thread(engine,s["source"],out,s["count"],model,"auto","off",lambda _x:None,
    whole=s["mode"]=="whole",part_seconds=s["part"] if s["mode"]=="parts" else None,
    gameplay=Path(s["game"]) if s["game"] else None,gameplay_position="bottom",
    banner=Path(s["banner"]) if s["banner"] else None,banner_count=s["ads"],banner_seconds=s["adsec"],notify=notify)
  progress_active["yes"]=False
  async with progress_async_lock: pass
  # Все события clip_ready, отправленные из рабочего потока, должны попасть в очередь.
  await asyncio.sleep(0)
  if result:
   with ACTIVE_LOCK: ACTIVE_PATHS.add(Path(result).resolve())
  clips=sorted(scheduled_paths) if scheduled_paths else (sorted(result.glob("clip-*.mp4")) if result else [])
  if not clips:
   if upload_tasks: await asyncio.gather(*upload_tasks,return_exceptions=True)
   if result and Path(result).exists(): shutil.rmtree(result,ignore_errors=True)
   try: out.rmdir()
   except OSError: pass
   await msg.edit_text("Обработка завершилась, но готовые MP4 не найдены. Попробуй ещё раз или пришли лог без токена.")
   return
  for i,path in enumerate(clips,1):
   if path not in scheduled_paths: schedule_upload(path,i,len(clips))
  if upload_tasks: await asyncio.gather(*upload_tasks,return_exceptions=True)
  # Удаляем локальные копии, которые Telegram подтвердил.
  for path in sent_paths:
   try: path.unlink(missing_ok=True)
   except OSError: pass
  # Превью и служебные JSON больше не нужны после отправки роликов.
  for path in Path(result).iterdir():
   if path.is_file() and path.suffix.lower()!=".mp4":
    try: path.unlink(missing_ok=True)
    except OSError: pass
  if not skipped:
   shutil.rmtree(result,ignore_errors=True)
   try: out.rmdir()
   except OSError: pass
   final=f"Готово! Все {sent_count} роликов отправлены в Telegram.\n\nЛокальные копии и временные файлы автоматически удалены — место освобождено."
  else:
   final=f"Отправлено {sent_count} из {len(clips)} роликов.\n"
   final+="Не отправились:\n"+"\n".join(skipped)
   final+=f"\n\nНеотправленные MP4 оставил на компьютере: {result}\nОни будут автоматически удалены через {RETENTION_SECONDS//3600} ч. после окончания срока хранения."
  await msg.edit_text(final)
 except Problem as e:
  progress_active["yes"]=False
  async with progress_async_lock: pass
  if upload_tasks: await asyncio.gather(*upload_tasks,return_exceptions=True)
  await msg.edit_text(f"Ошибка обработки: {e}")
 except Exception as e:
  progress_active["yes"]=False
  async with progress_async_lock: pass
  if upload_tasks: await asyncio.gather(*upload_tasks,return_exceptions=True)
  log.exception("processing failed (%s)",type(e).__name__)
  try: await msg.edit_text("Ошибка обработки. Подробности записаны в bot.log (токен API в лог больше не записывается).")
  except TelegramError: pass
 finally:
  progress_active["yes"]=False
  shutil.rmtree(s.get("work",""),ignore_errors=True)
  try: Path(s.get("work","")).parent.rmdir()
  except OSError: pass
  with ACTIVE_LOCK:
   if work_path: ACTIVE_PATHS.discard(work_path.resolve())
   if result: ACTIVE_PATHS.discard(Path(result).resolve())
  if S(c) is s: c.user_data.pop(KEY,None)

async def post_init(app):
 app.bot_data["sem"]=asyncio.Semaphore(1)
 app.bot_data["cleanup_task"]=asyncio.create_task(cleanup_loop())
 await app.bot.set_my_commands([("start","Начать"),("help","Инструкция"),("cancel","Отменить")])

def main():
 load_dotenv(ROOT/".env")
 os.environ.setdefault("HF_HOME", "/app/data/huggingface")
 Path(os.environ["HF_HOME"]).mkdir(parents=True,exist_ok=True)
 token=(os.getenv("BOT_TOKEN") or os.getenv("TELEGRAM_BOT_TOKEN") or os.getenv("API_TOKEN") or "").strip()
 global RETENTION_SECONDS
 RETENTION_SECONDS=max(1,int(os.getenv("RESULT_RETENTION_HOURS","6")))*3600
 if not token: raise SystemExit("Не найден BOT_TOKEN. Скопируй .env.example в .env и вставь токен от BotFather.")
 cleanup_stale()
 local=os.getenv("BOT_API_LOCAL_MODE","0").strip()=="1"
 request=HTTPXRequest(connection_pool_size=4,connect_timeout=30,read_timeout=180,write_timeout=180,pool_timeout=30)
 b=Application.builder().token(token).request(request)
 if local: b=b.local_mode(True).base_url(os.getenv("BOT_API_BASE_URL","http://127.0.0.1:8081/bot")).base_file_url(os.getenv("BOT_API_FILE_BASE_URL","http://127.0.0.1:8081/file/bot"))
 app=b.post_init(post_init).build(); app.bot_data["local"]=local
 app.add_handler(CommandHandler("start",start)); app.add_handler(CommandHandler("cancel",cancel)); app.add_handler(CommandHandler("help",help_cmd))
 app.add_handler(CallbackQueryHandler(callback)); app.add_handler(MessageHandler(filters.VIDEO,onvideo))
 app.add_handler(MessageHandler(filters.PHOTO,onphoto)); app.add_handler(MessageHandler(filters.Document.ALL,ondoc))
 app.add_handler(MessageHandler(filters.TEXT & ~filters.COMMAND,textmsg))
 log.info("Telegram bot is starting. Local API=%s",local); app.run_polling(drop_pending_updates=True)

if __name__=="__main__": main()
