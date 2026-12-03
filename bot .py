import asyncio, logging, math, os, shutil, tempfile
from pathlib import Path
from dotenv import load_dotenv
from telegram import InlineKeyboardButton as B, InlineKeyboardMarkup as K
from telegram.error import TelegramError, BadRequest
from telegram.ext import Application, CommandHandler, CallbackQueryHandler, MessageHandler, ContextTypes, filters
from clips.media import Problem, inspect_source
from clips.moments import part_duration_options, planned_part_count
from run import run as engine

ROOT=Path(__file__).resolve().parent; KEY="job"; TMP=ROOT/".bot_jobs"; OUT=ROOT/"results"/"telegram"
VID={".mp4",".mov",".mkv",".webm",".m4v",".avi"}; IMG={".png",".jpg",".jpeg",".webp"}
logging.basicConfig(level=logging.INFO,handlers=[logging.StreamHandler(),logging.FileHandler(ROOT/"bot.log",encoding="utf-8")])
log=logging.getLogger("bot")

def fmt(x):
 n=int(x); h,r=divmod(n,3600); m,s=divmod(r,60)
 return f"{h}:{m:02}:{s:02}" if h else f"{m}:{s:02}"
def S(c): return c.user_data.get(KEY)
def kb(rows): return K([[B(t,callback_data=d) for t,d in row] for row in rows])
def gkb(): return kb([[("Без игрового фона","g:off")],[("Готовый игровой фон","g:default")],[("Загрузить свой игровой ролик","g:upload")],[("Отмена","cancel")]])
def bkb(): return kb([[("Без баннера","b:off")],[("Загрузить свой баннер","b:upload")],[("Отмена","cancel")]])
def wd(uid):
 p=TMP/str(uid); p.mkdir(parents=True,exist_ok=True); return Path(tempfile.mkdtemp(dir=p))
def clear(c):
 s=c.user_data.pop(KEY,None)
 if s and not s.get("busy"): shutil.rmtree(s.get("work",""),ignore_errors=True)

async def dl(u,c,m,path):
 size=getattr(m,"file_size",None)
 if size is not None and size>20*1024*1024 and not c.application.bot_data["local"]:
  await u.effective_message.reply_text("Файл больше 20 МБ. Пришли ссылку на YouTube или настрой Local Bot API Server для больших файлов."); return False
 try:
  f=await c.bot.get_file(m.file_id); await f.download_to_drive(custom_path=path); return True
 except TelegramError as e:
  await u.effective_message.reply_text(f"Не удалось скачать файл: {str(e)[:300]}"); return False

async def start(u,c):
 s=S(c)
 if s and s.get("busy"): await u.effective_message.reply_text("Задание уже обрабатывается."); return
 clear(c)
 await u.effective_message.reply_text("Привет! Пришли видео файлом или ссылку на YouTube.\n\nЯ предложу оставить его целиком, разделить на части по 2,5 / 5 / 10 минут или найти лучшие моменты. Потом можно добавить игровой фон и свой рекламный баннер.\n\nВо время баннера оба видеослоя замирают, звук отключается, затем видео продолжается.\n/cancel — отменить настройку.")
async def help_cmd(u,c):
 await u.effective_message.reply_text(
  "Как пользоваться ботом:\n"
  "1. Пришли видео файлом или ссылку на YouTube.\n"
  "2. Выбери: оставить целиком, разделить на части или найти лучшие моменты.\n"
  "3. По желанию добавь игровой фон — готовый или свой.\n"
  "4. По желанию загрузи рекламный баннер и выбери число показов и длительность паузы.\n"
  "5. Нажми «Начать обработку».\n\n"
  "Во время рекламной паузы оба видеослоя замирают, звук отключается, затем ролик продолжается.\n"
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
 if s and s.get("wait")=="banner": await u.effective_message.reply_text("Сейчас нужна картинка баннера."); return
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
 if not s or s.get("wait")!="banner": await u.effective_message.reply_text("Баннер можно загрузить после выбора режима обработки."); return
 ex=Path(name or "banner.jpg").suffix.lower() or ".jpg"
 if ex not in IMG: await u.effective_message.reply_text("Формат баннера: PNG, JPG или WebP."); return
 p=Path(s["work"])/("banner"+ex)
 if await dl(u,c,m,p):
  s["banner"]=str(p); s["wait"]=None
  await u.effective_message.reply_text("Сколько раз показывать баннер на каждом готовом ролике?",
   reply_markup=kb([[("1","n:1"),("2","n:2"),("3","n:3")],[("Своё количество","n:custom")]]))
async def onvideo(u,c): 
 v=u.effective_message.video; await video(u,c,v,getattr(v,"file_name",None) or "video.mp4")
async def onphoto(u,c): await photo(u,c,u.effective_message.photo[-1],"banner.jpg")
async def ondoc(u,c):
 d=u.effective_message.document; name=d.file_name or "file"; ex=Path(name).suffix.lower(); mime=(d.mime_type or "").lower()
 if mime.startswith("image/") or ex in IMG: await photo(u,c,d,name)
 elif mime.startswith("video/") or ex in VID: await video(u,c,d,name)
 else: await u.effective_message.reply_text("Пришли видео или картинку PNG/JPG/WebP.")

async def summary(msg,s):
 if s["mode"]=="whole": mode="целиком"
 elif s["mode"]=="parts":
  n=planned_part_count(s["duration"],s["part"]); mode=f"части по {s['part']/60:g} мин — {n} файлов"
 else: mode=f"лучшие моменты — до {s['count']} роликов"
 game="нет" if not s["game"] else ("готовый" if Path(s["game"]).resolve()==(ROOT/"assets/gameplay/ball-escape.mp4").resolve() else "свой")
 ads="нет" if not s["banner"] else f"{s['ads']} раза на каждый ролик, по {s['adsec']:g} сек."
 await msg.reply_text(f"Проверь настройки:\nВидео: {s['title']}\nДлительность: {fmt(s['duration'])}\nРежим: {mode}\nИгровой фон: {game}\nБаннер: {ads}\n\nВо время баннера видео замирает и звук отключается.",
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
    await u.effective_message.reply_text("Длительность показа баннера?",reply_markup=kb([[("3 сек","sec:3"),("5 сек","sec:5"),("10 сек","sec:10")],[("Своё время","sec:custom")]]))
   else:
    v=float(t.replace(",", "."))
    if not math.isfinite(v) or not 1<=v<=30: raise ValueError
    s["adsec"]=v; s["wait"]=None; await summary(u.effective_message,s)
  except ValueError: await u.effective_message.reply_text("Неверное значение. Проверь диапазон и попробуй ещё раз.")
  return
 if s and s.get("busy"): await u.effective_message.reply_text("Задание обрабатывается."); return
 if s and w=="game": await u.effective_message.reply_text("Пришли игровое видео файлом."); return
 if s and w=="banner": await u.effective_message.reply_text("Пришли баннер картинкой."); return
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
 if d=="b:upload": s["wait"]="banner"; await q.edit_message_text("Пришли баннер PNG, JPG или WebP."); return
 if d.startswith("n:"):
  v=d.split(":")[1]
  if v=="custom": s["wait"]="count"; await q.edit_message_text("Введи количество показов от 1 до 10 на каждый готовый ролик."); return
  s["ads"]=int(v); await q.edit_message_text("Длительность показа?",reply_markup=kb([[("3 сек","sec:3"),("5 сек","sec:5"),("10 сек","sec:10")],[("Своё время","sec:custom")]])); return
 if d.startswith("sec:"):
  v=d.split(":")[1]
  if v=="custom": s["wait"]="adsec"; await q.edit_message_text("Введи длительность от 1 до 30 секунд."); return
  s["adsec"]=float(v); await summary(q.message,s); return
 if d=="run":
  s["busy"]=True
  await q.edit_message_text("Задание принято. Обработка начнётся в ближайшее время.")
  c.application.create_task(process(q.message,c,s)); return

async def process(msg,c,s):
 s["busy"]=True; uid=msg.chat_id; out=OUT/str(uid); out.mkdir(parents=True,exist_ok=True)
 loop=asyncio.get_running_loop(); progress_active={"yes":True}
 def notify(e):
  text=e.get("message")
  if text:
   async def edit_progress():
    if not progress_active["yes"]: return
    try: await msg.edit_text(text)
    except (BadRequest, TelegramError): pass
   try: loop.call_soon_threadsafe(lambda:c.application.create_task(edit_progress()))
   except RuntimeError: pass
 try:
  async with c.application.bot_data["sem"]:
   result=await asyncio.to_thread(engine,s["source"],out,s["count"],"small","auto","off",lambda _x:None,
    whole=s["mode"]=="whole",part_seconds=s["part"] if s["mode"]=="parts" else None,
    gameplay=Path(s["game"]) if s["game"] else None,gameplay_position="bottom",
    banner=Path(s["banner"]) if s["banner"] else None,banner_count=s["ads"],banner_seconds=s["adsec"],notify=notify)
  progress_active["yes"]=False
  clips=sorted(result.glob("clip-*.mp4")); sent=0; skipped=[]
  if not clips:
   await msg.edit_text(f"Обработка завершилась, но MP4 не найдены. Папка: {result}"); return
  limit=LOCAL_UL if c.application.bot_data["local"] else UL
  for i,p in enumerate(clips,1):
   if p.stat().st_size>limit: skipped.append(p.name); continue
   try:
    with p.open("rb") as f: await c.bot.send_video(chat_id=uid,video=f,caption=f"Готовый ролик {i}/{len(clips)}",supports_streaming=True)
    sent+=1; await asyncio.sleep(1.05)
   except TelegramError: log.exception("send failed"); skipped.append(p.name)
  msgtext=f"Готово! Отправлено {sent} из {len(clips)} роликов.\nФайлы сохранены: {result}"
  if skipped: msgtext+="\nНе отправлены (превышен лимит Telegram или ошибка): "+", ".join(skipped)
  await msg.edit_text(msgtext)
 except Problem as e: await msg.edit_text(f"Ошибка обработки: {e}")
 except Exception:
  log.exception("processing failed")
  try: await msg.edit_text("Ошибка обработки. Подробности смотри в bot.log.")
  except TelegramError: pass
 finally:
  shutil.rmtree(s.get("work",""),ignore_errors=True)
  if S(c) is s: c.user_data.pop(KEY,None)

async def post_init(app):
 app.bot_data["sem"]=asyncio.Semaphore(1)
 await app.bot.set_my_commands([("start","Начать"),("help","Инструкция"),("cancel","Отменить")])

def main():
 load_dotenv(ROOT/".env"); token=os.getenv("BOT_TOKEN","").strip()
 if not token: raise SystemExit("Не найден BOT_TOKEN. Скопируй .env.example в .env и вставь токен от BotFather.")
 local=os.getenv("BOT_API_LOCAL_MODE","0").strip()=="1"
 b=Application.builder().token(token)
 if local: b=b.local_mode(True).base_url(os.getenv("BOT_API_BASE_URL","http://127.0.0.1:8081/bot")).base_file_url(os.getenv("BOT_API_FILE_BASE_URL","http://127.0.0.1:8081/file/bot"))
 app=b.post_init(post_init).build(); app.bot_data["local"]=local
 app.add_handler(CommandHandler("start",start)); app.add_handler(CommandHandler("cancel",cancel)); app.add_handler(CommandHandler("help",help_cmd))
 app.add_handler(CallbackQueryHandler(callback)); app.add_handler(MessageHandler(filters.VIDEO,onvideo))
 app.add_handler(MessageHandler(filters.PHOTO,onphoto)); app.add_handler(MessageHandler(filters.Document.ALL,ondoc))
 app.add_handler(MessageHandler(filters.TEXT & ~filters.COMMAND,textmsg))
 log.info("Telegram bot is starting. Local API=%s",local); app.run_polling(drop_pending_updates=True)

if __name__=="__main__": main()
